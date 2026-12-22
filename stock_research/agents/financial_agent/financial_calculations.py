from __future__ import annotations

from typing import Iterable


class FinancialCalculations:
    @staticmethod
    def percentage_change(
        current: float | None,
        previous: float | None,
    ) -> float | None:
        if current is None or previous in (None, 0):
            return None
        return ((current - previous) / abs(previous)) * 100

    @staticmethod
    def growth_series(
        values: dict[str, float | None],
        descending_periods: bool = False,
    ) -> list[dict]:
        periods = sorted(
            (period for period, value in values.items() if value is not None),
            reverse=descending_periods,
        )
        if descending_periods:
            ordered = periods
        else:
            ordered = periods

        result = []
        for index in range(1, len(ordered)):
            current_period = ordered[index]
            previous_period = ordered[index - 1]
            if descending_periods:
                current_period, previous_period = previous_period, current_period

            growth = FinancialCalculations.percentage_change(
                values.get(current_period),
                values.get(previous_period),
            )
            result.append({
                "period": current_period,
                "base_period": previous_period,
                "growth_percent": round(growth, 4) if growth is not None else None,
            })
        return result

    @staticmethod
    def cagr(
        start_value: float | None,
        end_value: float | None,
        years: int,
    ) -> float | None:
        if start_value in (None, 0) or end_value is None or years <= 0:
            return None
        ratio = end_value / abs(start_value)
        if ratio < 0:
            return None
        return round(((ratio ** (1 / years)) - 1) * 100, 4)

    @classmethod
    def cagr_from_series(
        cls,
        values: dict[str, float | None],
        target_years: int,
    ) -> float | None:
        numbered = {}
        for period, value in values.items():
            if value is None:
                continue
            try:
                year = int(str(period)[:4])
            except (TypeError, ValueError):
                continue
            numbered[year] = value

        if not numbered:
            return None

        latest_year = max(numbered)
        start_candidates = [
            year for year in numbered
            if year <= latest_year - target_years
        ]
        if not start_candidates:
            earliest_year = min(numbered)
            if latest_year - earliest_year < 1:
                return None
            start_year = earliest_year
        else:
            start_year = max(start_candidates)

        actual_years = latest_year - start_year
        if actual_years < 1:
            return None
        return cls.cagr(numbered[start_year], numbered[latest_year], actual_years)

    @classmethod
    def margin(
        cls,
        numerator: dict[str, float | None],
        denominator: dict[str, float | None],
    ) -> dict[str, float | None]:
        periods = sorted(set(numerator) & set(denominator))
        result = {}
        for period in periods:
            top = numerator.get(period)
            base = denominator.get(period)
            if top is None or base in (None, 0):
                result[period] = None
            else:
                result[period] = round((top / base) * 100, 4)
        return result

    @staticmethod
    def operating_profit_from_sales_expenses(
        sales: dict[str, float | None],
        expenses: dict[str, float | None],
    ) -> dict[str, float | None]:
        periods = sorted(set(sales) & set(expenses))
        return {
            period: sales[period] - expenses[period]
            if sales.get(period) is not None and expenses.get(period) is not None
            else None
            for period in periods
        }

    @staticmethod
    def positive_growth_percentage(
        growth_values: Iterable[dict],
    ) -> float | None:
        values = [
            item["growth_percent"]
            for item in growth_values
            if item.get("growth_percent") is not None
        ]
        if not values:
            return None
        positive = sum(value > 0 for value in values)
        return round((positive / len(values)) * 100, 4)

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
