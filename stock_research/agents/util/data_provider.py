from __future__ import annotations

import io
import re
from calendar import monthrange
from datetime import date
from typing import Any

from openpyxl import load_workbook

from stock_research.config.settings import settings
from stock_research.database.workbook_store import default_workbook_store
from stock_research.data_collection.providers.upstox.upstox_provider import (
    UpstoxProvider,
)

from .financial_calculations import FinancialCalculations
from stock_research.agents.valuation_agent.valuation_data_validation import (
    find_conflicts,
)


class FinancialMetricDataProvider:
    def __init__(
        self,
        workbooks: Any | None = None,
        upstox_provider: Any | None = None,
    ) -> None:
        self._workbooks = workbooks
        self.upstox = upstox_provider or self._create_upstox_provider()
        self.calculations = FinancialCalculations

    def _create_upstox_provider(self) -> UpstoxProvider | None:
        if not settings.UPSTOX_ACCESS_TOKEN:
            return None
        return UpstoxProvider(
            access_token=settings.UPSTOX_ACCESS_TOKEN,
            base_url=settings.UPSTOX_BASE_URL,
            historical_base_url=settings.UPSTOX_V3_BASE_URL,
        )

    @staticmethod
    def _normalize_key(value: Any) -> str:
        if value is None:
            return ""
        normalized = re.sub(r"[^a-z0-9]+", "_", str(value).strip().lower())
        return normalized.strip("_")

    @staticmethod
    def _number(value: Any) -> float | None:
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return float(value)
        text = str(value).strip().replace(",", "")
        if text in ("", "-", "--", "N/A", "NA"):
            return None
        try:
            return float(text)
        except ValueError:
            return None

    @staticmethod
    def _annual_period(value: Any) -> str | None:
        if value is None:
            return None
        match = re.search(r"(19|20)\d{2}", str(value).strip())
        return match.group(0) if match else None

    @staticmethod
    def _quarter_period(value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        match = re.match(r"(\d{4})-(\d{2})-(\d{2})", text)
        if match:
            year, month, day = match.groups()
            return f"{year}-{month}-{day}"
        match = re.search(
            r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b"
            r".*?(20\d{2})",
            text,
        )
        if match:
            month = {
                "Jan": "01", "Feb": "02", "Mar": "03", "Apr": "04",
                "May": "05", "Jun": "06", "Jul": "07", "Aug": "08",
                "Sep": "09", "Oct": "10", "Nov": "11", "Dec": "12",
            }[match.group(1)]
            year = int(match.group(2))
            month_number = int(month)
            last_day = monthrange(year, month_number)[1]
            return f"{year}-{month}-{last_day:02d}"
        return None

    @property
    def workbooks(self) -> Any:
        """The uploaded Screener files, from the database unless given."""
        if self._workbooks is None:
            self._workbooks = default_workbook_store()
        return self._workbooks

    def find_workbook(self, symbol: str) -> str:
        """ISIN of a stock that has a Screener file, or FileNotFoundError."""
        return self.workbooks.find(symbol=symbol)

    def _extract_excel_section(
        self,
        sheet: Any,
        section_marker: str,
        stop_marker: str,
        period_kind: str,
    ) -> dict[str, dict[str, float]]:
        section_row = None
        for row in range(1, sheet.max_row + 1):
            value = str(sheet.cell(row, 1).value or "").strip()
            if value == section_marker:
                section_row = row
                break
        if section_row is None:
            return {}

        report_row = None
        for row in range(section_row + 1, sheet.max_row + 1):
            value = str(sheet.cell(row, 1).value or "").strip()
            if value == "Report Date":
                report_row = row
                break
            if value == stop_marker:
                break
        if report_row is None:
            return {}

        headers = {}
        for column in range(2, sheet.max_column + 1):
            raw = sheet.cell(report_row, column).value
            period = (
                self._annual_period(raw)
                if period_kind == "annual"
                else self._quarter_period(raw)
            )
            if period:
                headers[column] = period

        result: dict[str, dict[str, float]] = {}
        for row in range(report_row + 1, sheet.max_row + 1):
            label = str(sheet.cell(row, 1).value or "").strip()
            if label == stop_marker:
                break
            if not label or label in ("RATIOS:", "TRENDS:", "DERIVED:"):
                continue
            key = self._normalize_key(label)
            if not key:
                continue
            for column, period in headers.items():
                value = self._number(sheet.cell(row, column).value)
                if value is not None:
                    result.setdefault(key, {})[period] = value
        return result

    def _extract_upstox_history(
        self,
        response: dict[str, Any],
        fields: tuple[str, ...],
        history_key: str,
        period_kind: str = "annual",
    ) -> dict[str, dict[str, float]]:
        data = response.get("data") if isinstance(response, dict) else None
        if not isinstance(data, dict):
            return {}

        result: dict[str, dict[str, float]] = {}
        summary_items = data.get(history_key, [])
        if isinstance(summary_items, list):
            for item in summary_items:
                category = item.get("category") if isinstance(item, dict) else None
                key = self._normalize_key(category)
                if key not in fields:
                    continue
                for history in item.get("history", []) or []:
                    period = (
                        self._quarter_period(history.get("period"))
                        if period_kind == "quarter"
                        else self._annual_period(history.get("period"))
                    )
                    value = self._number(history.get("value"))
                    if period and value is not None:
                        result.setdefault(key, {})[period] = value

        for item in data.get("full_statement", []) or []:
            particular = item.get("particular")
            key = self._normalize_key(particular)
            if key not in fields:
                continue
            for history in item.get("history", []) or []:
                period = (
                    self._quarter_period(history.get("period"))
                    if period_kind == "quarter"
                    else self._annual_period(history.get("period"))
                )
                value = self._number(history.get("value"))
                if period and value is not None:
                    result.setdefault(key, {})[period] = value
        return result

    def _extract_upstox_income(
        self,
        response: dict[str, Any],
        period_kind: str = "annual",
    ) -> dict[str, dict[str, float]]:
        fields = (
            "sales", "revenue", "net_profit", "profit_after_tax",
            "operating_profit", "profit_before_tax", "depreciation",
            "interest", "eps", "eps_basic", "eps_diluted", "tax",
        )
        return self._extract_upstox_history(
            response,
            fields,
            "income_statement",
            period_kind,
        )

    def _extract_upstox_balance(
        self,
        response: dict[str, Any],
    ) -> dict[str, dict[str, float]]:
        data = response.get("data") if isinstance(response, dict) else None
        if not isinstance(data, dict):
            return {}

        result: dict[str, dict[str, float]] = {}
        for item in data.get("history", []) or []:
            period = self._annual_period(item.get("period"))
            if not period:
                continue
            total_assets = self._number(item.get("total_asset"))
            total_liabilities = self._number(item.get("total_liability"))
            if total_assets is not None:
                result.setdefault("total_assets", {})[period] = total_assets
            if total_liabilities is not None:
                result.setdefault("total_liabilities", {})[period] = total_liabilities

        fields = (
            "equity_share_capital",
            "reserves",
            "borrowings",
            "total",
            "total_assets",
            "current_assets",
            "current_liabilities",
            "inventory",
            "receivables",
            "trade_receivables",
            "trade_payables",
            "cash_and_cash_equivalents",
            "cash_and_bank",
            "cash_bank",
            "short_term_investments",
            "no_of_equity_shares",
        )
        for item in data.get("full_statement", []) or []:
            key = self._normalize_key(item.get("particular"))
            if key not in fields:
                continue
            for history in item.get("history", []) or []:
                period = self._annual_period(history.get("period"))
                value = self._number(history.get("value"))
                if period and value is not None:
                    result.setdefault(key, {})[period] = value
        return result

    @staticmethod
    def _merge_series(
        primary: dict[str, dict[str, float]],
        fallback: dict[str, dict[str, float]],
        key: str,
    ) -> tuple[dict[str, float], dict[str, str]]:
        values = {}
        sources = {}
        periods = sorted(set(primary.get(key, {})) | set(fallback.get(key, {})))
        for period in periods:
            if period in primary.get(key, {}):
                values[period] = primary[key][period]
                sources[period] = "upstox"
            elif period in fallback.get(key, {}):
                values[period] = fallback[key][period]
                sources[period] = "screener_excel"
        return values, sources

    def _derive_eps(
        self,
        net_profit: dict[str, float],
        balance_primary: dict[str, dict[str, float]],
        balance_fallback: dict[str, dict[str, float]],
        net_profit_sources: dict[str, str],
    ) -> tuple[dict[str, float], dict[str, str]]:
        eps = {}
        sources = {}
        primary_shares = balance_primary.get("no_of_equity_shares", {})
        fallback_shares = balance_fallback.get("no_of_equity_shares", {})
        for period, profit in net_profit.items():
            if profit is None:
                continue
            shares = primary_shares.get(period) or fallback_shares.get(period)
            if shares not in (None, 0):
                eps[period] = round((profit * 10_000_000) / shares, 4)
                sources[period] = (
                    "upstox_calculated"
                    if period in primary_shares
                    else "screener_excel_calculated"
                )
        return eps, sources

    @staticmethod
    def _build_metric_observations(
        primary: dict[str, dict[str, float]],
        fallback: dict[str, dict[str, float]],
        key: str,
        *,
        metric: str,
        reporting_basis: str = "CONSOLIDATED",
        primary_source_field: str | None = None,
        fallback_source_field: str | None = None,
    ) -> tuple[list[dict], list[dict]]:
        observations = []
        conflicts = []
        for period in sorted(
            set(primary.get(key, {})) | set(fallback.get(key, {}))
        ):
            source_values = []
            primary_value = primary.get(key, {}).get(period)
            fallback_value = fallback.get(key, {}).get(period)
            if primary_value is not None:
                source_values.append({
                    "metric": metric,
                    "value": primary_value,
                    "period": period,
                    "unit": "INR_CRORE",
                    "reporting_basis": reporting_basis,
                    "source": "UPSTOX",
                    "source_field": primary_source_field or key,
                    "status": "validated",
                })
            if fallback_value is not None:
                source_values.append({
                    "metric": metric,
                    "value": fallback_value,
                    "period": period,
                    "unit": "INR_CRORE",
                    "reporting_basis": "STANDALONE_OR_UNVERIFIED",
                    "source": "SCREENER",
                    "source_field": fallback_source_field or key,
                    "status": "validated",
                })
            observations.append({
                "metric": metric,
                "period": period,
                "source_observations": source_values,
                "status": "conflicting" if len(source_values) > 1 and primary_value != fallback_value else "validated",
            })
            if (
                primary_value is not None
                and fallback_value is not None
                and primary_value != fallback_value
            ):
                denominator = abs(fallback_value)
                difference = (
                    ((primary_value - fallback_value) / denominator * 100)
                    if denominator
                    else None
                )
                conflicts.append({
                    "metric": metric,
                    "period": period,
                    "primary_source_value": primary_value,
                    "fallback_source_value": fallback_value,
                    "difference_percent": (
                        round(difference, 4)
                        if difference is not None
                        else None
                    ),
                    "resolution_status": "incompatible",
                    "reason": (
                        "Upstox consolidated Profit After Tax differs materially "
                        "from Screener standalone-or-unverified Net Profit; "
                        "the values are incompatible until accounting basis and "
                        "attributable earnings are reconciled."
                    ),
                })
        return observations, conflicts

    def _merge_equity(
        self,
        upstox_balance: dict[str, dict[str, float]],
        excel_balance: dict[str, dict[str, float]],
    ) -> tuple[dict[str, float], dict[str, str]]:
        equity = {}
        sources = {}
        periods = sorted(
            set(upstox_balance.get("equity_share_capital", {}))
            | set(excel_balance.get("equity_share_capital", {}))
        )
        for period in periods:
            capital = upstox_balance.get("equity_share_capital", {}).get(period)
            reserves = upstox_balance.get("reserves", {}).get(period)
            source = "upstox"
            if capital is None:
                capital = excel_balance.get("equity_share_capital", {}).get(period)
                source = "screener_excel"
            if reserves is None:
                reserves = excel_balance.get("reserves", {}).get(period)
                source = "mixed" if capital is not None else "screener_excel"
            if capital is not None and reserves is not None:
                equity[period] = capital + reserves
                sources[period] = source
        return equity, sources

    @staticmethod
    def _quarterly_year_over_year(values: dict[str, float]) -> list[dict]:
        result = []
        for period in sorted(values):
            year, month, day = period.split("-")
            previous = f"{int(year) - 1}-{month}-{day}"
            if previous not in values:
                continue
            base = values[previous]
            growth = None
            if base not in (None, 0):
                growth = round(((values[period] - base) / abs(base)) * 100, 4)
            result.append({
                "period": period,
                "base_period": previous,
                "growth_percent": growth,
            })
        return result

    def _extract_excel_historical_prices(
        self,
        sheet: Any,
    ) -> list[dict[str, Any]]:
        report_row = None
        price_row = None
        for row in range(1, sheet.max_row + 1):
            label = str(sheet.cell(row, 1).value or "").strip()
            if label == "Report Date" and report_row is None:
                report_row = row
            if label == "PRICE:":
                price_row = row
        if report_row is None or price_row is None:
            return []

        observations = []
        for column in range(2, sheet.max_column + 1):
            raw_date = sheet.cell(report_row, column).value
            close = self._number(sheet.cell(price_row, column).value)
            if close is not None:
                period = self._annual_period(raw_date)
                if period:
                    observations.append({
                        "timestamp": f"{period}-03-31",
                        "close": close,
                        "source": "SCREENER",
                    })
        return observations

    def _extract_upstox_cash_flow(
        self,
        response: dict[str, Any],
    ) -> dict[str, dict[str, float]]:
        data = response.get("data") if isinstance(response, dict) else None
        if not isinstance(data, dict):
            return {}

        fields = (
            "profit_before_tax",
            "depreciation",
            "change_in_assets",
            "change_in_liabilities",
            "change_in_wc",
            "cash_flow_from_operations",
            "cash_flow_from_investing",
            "cash_flow_from_financing",
            "total_cash_flow",
            "cash_start_of_the_year",
            "cash_end_of_the_year",
        )
        return self._extract_upstox_history(
            response,
            fields,
            "full_statement",
        )

    @staticmethod
    def _ttm_from_quarters(
        values: dict[str, float | None],
        sources: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        periods = sorted(period for period, value in values.items() if value is not None)
        if len(periods) < 4:
            return {
                "status": "unavailable",
                "value": None,
                "periods": periods,
                "missing_quarters": [],
            }
        latest_periods = periods[-4:]
        if sources:
            latest_sources = {
                sources.get(period)
                for period in latest_periods
            }
            if len(latest_sources) != 1 or None in latest_sources:
                return {
                    "status": "invalid",
                    "value": None,
                    "periods": latest_periods,
                    "missing_quarters": [
                        "TTM periods mix incompatible sources"
                    ],
                }
        try:
            parsed_dates = [date.fromisoformat(period) for period in latest_periods]
        except ValueError:
            parsed_dates = []
        if len(parsed_dates) == 4:
            consecutive = all(
                (
                    (parsed_dates[index].year * 12 + parsed_dates[index].month)
                    - (parsed_dates[index - 1].year * 12 + parsed_dates[index - 1].month)
                    == 3
                )
                for index in range(1, 4)
            )
        else:
            consecutive = False
        if not consecutive:
            return {
                "status": "invalid",
                "value": None,
                "periods": latest_periods,
                "missing_quarters": [
                    "Four consecutive quarter periods are required"
                ],
            }
        values_by_period = [values[period] for period in latest_periods]
        if any(value is None for value in values_by_period):
            return {
                "status": "invalid",
                "value": None,
                "periods": latest_periods,
                "missing_quarters": [
                    period
                    for period, value in zip(latest_periods, values_by_period)
                    if value is None
                ],
            }
        return {
            "status": "available",
            "value": round(sum(values_by_period), 4),
            "periods": latest_periods,
            "missing_quarters": [],
            "source": (
                next(iter({
                    sources[period]
                    for period in latest_periods
                    if period in sources
                }))
                if sources
                else None
            ),
        }

    def collect_market_data(
        self,
        isin: str | None,
    ) -> dict[str, Any]:
        """Collect current and historical market prices separately from fundamentals."""
        if not isin or not self.upstox:
            return {
                "current_price": None,
                "historical_prices": [],
                "instrument_key": None,
                "status": "unavailable",
            }

        normalized_isin = isin.strip().upper()
        instrument_candidates = (
            f"NSE_EQ|{normalized_isin}",
            f"BSE_EQ|{normalized_isin}",
        )
        last_error = None
        for instrument_key in instrument_candidates:
            try:
                response = self.upstox.get_historical_data(
                    instrument_key=instrument_key,
                    unit="days",
                    interval=1,
                )
                candles = (
                    response.get("data", {}).get("candles", [])
                    if isinstance(response, dict)
                    else []
                )
                observations = []
                for candle in candles:
                    if not isinstance(candle, list) or len(candle) < 5:
                        continue
                    timestamp = candle[0]
                    close = self._number(candle[4])
                    if timestamp is not None and close is not None:
                        observations.append({
                            "timestamp": str(timestamp),
                            "close": close,
                        })
                observations.sort(key=lambda item: item["timestamp"])
                if observations:
                    return {
                        "current_price": observations[-1]["close"],
                        "historical_prices": observations,
                        "instrument_key": instrument_key,
                        "status": "available",
                    }
            except Exception as exc:
                last_error = str(exc)

        return {
            "current_price": None,
            "historical_prices": [],
            "instrument_key": None,
            "status": "unavailable",
            "error": last_error,
        }

    def collect(
        self,
        isin: str | None = None,
        company_hint: str | None = None,
    ) -> dict[str, Any]:
        # By the ISIN if there is one, else by the symbol. Never by a similar name.
        resolved_isin = self.workbooks.find(isin=isin, symbol=None if isin else company_hint)
        content = self.workbooks.content(resolved_isin)

        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        sheet = workbook["Data Sheet"]
        company_name = str(sheet["B1"].value or "")
        annual_excel = self._extract_excel_section(
            sheet, "PROFIT & LOSS", "Quarters", "annual"
        )
        quarter_excel = self._extract_excel_section(
            sheet, "Quarters", "BALANCE SHEET", "quarter"
        )
        balance_excel = self._extract_excel_section(
            sheet, "BALANCE SHEET", "CASH FLOW", "annual"
        )
        cash_excel = self._extract_excel_section(
            sheet, "CASH FLOW:", "PRICE:", "annual"
        )
        excel_historical_prices = self._extract_excel_historical_prices(sheet)
        workbook.close()

        upstox_income = {}
        upstox_quarters = {}
        upstox_balance = {}
        upstox_cash = {}
        upstox_cash_details = {}
        provider_errors = {}

        if self.upstox:
            try:
                upstox_income = self._extract_upstox_income(
                    self.upstox.get_income_statement(
                        resolved_isin,
                        statement_type="consolidated",
                        time_period="yearly",
                    )
                )
            except Exception as exc:
                provider_errors["income_statement"] = str(exc)
            try:
                upstox_quarters = self._extract_upstox_income(
                    self.upstox.get_income_statement(
                        resolved_isin,
                        statement_type="consolidated",
                        time_period="quarterly",
                    ),
                    period_kind="quarter",
                )
            except Exception as exc:
                provider_errors["quarterly_income_statement"] = str(exc)
            try:
                upstox_balance = self._extract_upstox_balance(
                    self.upstox.get_balance_sheet(resolved_isin)
                )
            except Exception as exc:
                provider_errors["balance_sheet"] = str(exc)
            try:
                upstox_cash_response = self.upstox.get_cash_flow(resolved_isin)
                upstox_cash = self._extract_upstox_history(
                    upstox_cash_response,
                    (
                        "operating",
                        "investing",
                        "financing",
                        "net_cash_flow",
                    ),
                    "cash_flow",
                )
                upstox_cash = {
                    "cash_from_operating_activity": upstox_cash.pop(
                        "operating", {}
                    ),
                    "cash_from_investing_activity": upstox_cash.pop(
                        "investing", {}
                    ),
                    "cash_from_financing_activity": upstox_cash.pop(
                        "financing", {}
                    ),
                    "net_cash_flow": upstox_cash.pop("net_cash_flow", {}),
                }
                upstox_cash_details = self._extract_upstox_cash_flow(
                    upstox_cash_response
                )
            except Exception as exc:
                provider_errors["cash_flow"] = str(exc)
        else:
            provider_errors["provider"] = "UPSTOX_ACCESS_TOKEN is not configured"

        sales, sales_sources = self._merge_series(
            upstox_income, annual_excel, "sales"
        )
        if not sales:
            sales, sales_sources = self._merge_series(
                upstox_income, annual_excel, "revenue"
            )
        net_profit, net_profit_sources = self._merge_series(
            upstox_income, annual_excel, "net_profit"
        )
        net_profit_primary = (
            upstox_income.get("net_profit")
            or upstox_income.get("profit_after_tax")
            or {}
        )
        net_profit_observations, net_profit_conflicts = (
            self._build_metric_observations(
                {"net_profit": net_profit_primary},
                {"net_profit": annual_excel.get("net_profit", {})},
                "net_profit",
                metric="net_profit",
                primary_source_field="profit_after_tax",
                fallback_source_field="net_profit",
            )
        )
        for conflict in net_profit_conflicts:
            period = conflict["period"]
            net_profit[period] = None
            net_profit_sources[period] = "incompatible"
        operating_profit, operating_profit_sources = self._merge_series(
            upstox_income, annual_excel, "operating_profit"
        )
        pbt, pbt_sources = self._merge_series(
            upstox_income, annual_excel, "profit_before_tax"
        )
        depreciation, depreciation_sources = self._merge_series(
            upstox_income, annual_excel, "depreciation"
        )
        tax, tax_sources = self._merge_series(
            upstox_income, annual_excel, "tax"
        )
        interest, interest_sources = self._merge_series(
            upstox_income, annual_excel, "interest"
        )
        eps, eps_sources = self._merge_series(
            upstox_income, annual_excel, "eps"
        )
        if not eps:
            eps, eps_sources = self._derive_eps(
                net_profit,
                upstox_balance,
                balance_excel,
                net_profit_sources,
            )

        gross_profit = {}
        for period in sales:
            raw_material = annual_excel.get("raw_material_cost", {}).get(period)
            inventory_change = annual_excel.get("change_in_inventory", {}).get(period)
            power = annual_excel.get("power_and_fuel", {}).get(period)
            other_mfr = annual_excel.get("other_mfr_exp", {}).get(period)
            if None not in (raw_material, inventory_change, power, other_mfr):
                gross_profit[period] = (
                    sales[period]
                    - raw_material
                    - inventory_change
                    - power
                    - other_mfr
                )

        ebitda = {}
        for period in sorted(set(pbt) & set(depreciation) & set(interest)):
            ebitda[period] = (
                pbt[period] + depreciation[period] + interest[period]
            )

        annual_growth = {
            "sales": self.calculations.growth_series(sales),
            "net_profit": self.calculations.growth_series(net_profit),
            "operating_profit": self.calculations.growth_series(operating_profit),
            "ebitda": self.calculations.growth_series(ebitda),
            "eps": self.calculations.growth_series(eps),
        }

        quarter_revenue, quarter_revenue_sources = self._merge_series(
            upstox_quarters, quarter_excel, "sales"
        )
        if not quarter_revenue:
            quarter_revenue, quarter_revenue_sources = self._merge_series(
                upstox_quarters, quarter_excel, "revenue"
            )
        quarter_net_profit, quarter_net_profit_sources = self._merge_series(
            {},
            quarter_excel,
            "net_profit",
        )
        quarter_eps, quarter_eps_sources = self._merge_series(
            upstox_quarters,
            {},
            "eps_diluted",
        )
        if not quarter_eps:
            quarter_eps, quarter_eps_sources = self._merge_series(
                upstox_quarters,
                {},
                "eps_basic",
            )
        quarter_eps_map = quarter_eps
        ttm_revenue = self._ttm_from_quarters(
            quarter_revenue,
            quarter_revenue_sources,
        )
        ttm_net_profit = self._ttm_from_quarters(
            quarter_net_profit,
            quarter_net_profit_sources,
        )
        ttm_eps = self._ttm_from_quarters(
            quarter_eps_map,
            quarter_eps_sources,
        )
        if ttm_eps["status"] != "available" and ttm_net_profit["status"] == "available":
            latest_period = ttm_net_profit["periods"][-1]
            latest_shares = (
                upstox_balance.get("no_of_equity_shares", {}).get(
                    latest_period[:4]
                )
                or balance_excel.get("no_of_equity_shares", {}).get(
                    latest_period[:4]
                )
            )
            if latest_shares not in (None, 0):
                ttm_eps = {
                    "status": "available",
                    "value": round(
                        (ttm_net_profit["value"] * 10_000_000) / latest_shares,
                        4,
                    ),
                    "periods": ttm_net_profit["periods"],
                    "missing_quarters": [],
                    "method": "ttm_attributable_earnings_over_latest_share_count",
                    "source": "SCREENER_CALCULATED",
                    "basis_status": "provisional",
                    "required_data": "weighted_average_diluted_shares",
                }
        quarter_ttm = {
            "revenue": ttm_revenue,
            "net_profit": ttm_net_profit,
            "eps": ttm_eps,
            "reporting_basis": "UNVERIFIED",
            "attribution_basis": "UNVERIFIED",
            "validation_status": "provisional",
            "metric_metadata": {
                "revenue": {
                    "metric": "revenue",
                    "reporting_basis": "UNVERIFIED",
                    "attribution_basis": "NOT_APPLICABLE",
                    "source": "SCREENER",
                    "source_field": "Sales",
                    "validation_status": "provisional",
                },
                "net_profit": {
                    "metric": "net_profit",
                    "reporting_basis": "UNVERIFIED",
                    "attribution_basis": "UNVERIFIED",
                    "source": "SCREENER",
                    "source_field": "Net profit",
                    "validation_status": "provisional",
                },
                "eps": {
                    "metric": "EPS",
                    "reporting_basis": "UNVERIFIED",
                    "attribution_basis": "UNVERIFIED",
                    "source": "SCREENER_CALCULATED",
                    "source_field": "TTM attributable earnings / latest share count",
                    "validation_status": "provisional",
                    "missing_required_input": "weighted_average_diluted_shares",
                },
            },
            "metric_definition": {
                "revenue": "screener_quarterly_sales",
                "net_profit": "screener_quarterly_net_profit",
                "eps": "provisional_ttm_attributable_earnings_latest_share_count",
            },
            "status": (
                "available"
                if all(
                    item["status"] == "available"
                    for item in (ttm_revenue, ttm_net_profit, ttm_eps)
                )
                else "unavailable"
            ),
        }
        quarterly_yoy = self._quarterly_year_over_year(quarter_revenue)
        quarterly_qoq = self.calculations.growth_series(quarter_revenue)

        gross_margin = self.calculations.margin(gross_profit, sales)
        operating_margin = self.calculations.margin(operating_profit, sales)
        ebitda_margin = self.calculations.margin(ebitda, sales)
        net_margin = self.calculations.margin(net_profit, sales)

        equity, equity_sources = self._merge_equity(
            upstox_balance, balance_excel
        )
        borrowings, borrowings_sources = self._merge_series(
            upstox_balance, balance_excel, "borrowings"
        )
        total_assets, total_assets_sources = self._merge_series(
            upstox_balance, balance_excel, "total"
        )
        if not total_assets:
            total_assets, total_assets_sources = self._merge_series(
                upstox_balance, balance_excel, "total_assets"
            )

        roe = {}
        roce = {}
        roa = {}
        for period in sorted(set(net_profit) & set(equity)):
            if net_profit[period] is not None and equity[period] not in (None, 0):
                roe[period] = round(
                    (net_profit[period] / equity[period]) * 100, 4
                )
        for period in sorted(set(pbt) & set(interest) & set(equity)):
            capital_employed = equity[period] + borrowings.get(period, 0)
            if capital_employed not in (None, 0):
                roce[period] = round(
                    ((pbt[period] + interest[period]) / capital_employed) * 100,
                    4,
                )
        for period in sorted(set(net_profit) & set(total_assets)):
            if net_profit[period] is not None and total_assets[period] not in (None, 0):
                roa[period] = round(
                    (net_profit[period] / total_assets[period]) * 100,
                    4,
                )

        cash_from_operations, operating_cash_sources = self._merge_series(
            upstox_cash,
            cash_excel,
            "cash_from_operating_activity",
        )
        investing_cash_flow, investing_cash_sources = self._merge_series(
            upstox_cash,
            cash_excel,
            "cash_from_investing_activity",
        )
        financing_cash_flow, financing_cash_sources = self._merge_series(
            upstox_cash,
            cash_excel,
            "cash_from_financing_activity",
        )
        change_in_working_capital = {}
        change_in_working_capital_sources = {}
        for source_values, source_name in (
            (upstox_cash_details.get("change_in_wc", {}), "upstox"),
            (cash_excel.get("change_in_working_capital", {}), "screener_excel"),
        ):
            for period, value in source_values.items():
                if period not in change_in_working_capital:
                    change_in_working_capital[period] = value
                    change_in_working_capital_sources[period] = source_name

        balance_series = {}

        def balance_value(period: str, normalized_key: str):
            primary = upstox_balance.get(normalized_key, {})
            fallback = balance_excel.get(normalized_key, {})
            if period in primary:
                return primary[period]
            return fallback.get(period)

        health_periods = sorted(set(sales)
            | set(net_profit)
            | set(borrowings)
            | set(equity)
            | set(total_assets)
            | set(cash_from_operations)
            | set(investing_cash_flow)
            | set(financing_cash_flow)
            | set(change_in_working_capital))
        for period in health_periods:
            balance_sheet = {
                "total_assets": total_assets.get(period),
                "shareholders_equity": equity.get(period),
                "total_debt": borrowings.get(period),
                "long_term_borrowings": balance_value(
                    period, "long_term_borrowings"
                ),
                "short_term_borrowings": balance_value(
                    period, "short_term_borrowings"
                ),
                "current_maturities_of_long_term_debt": balance_value(
                    period, "current_maturities_of_long_term_debt"
                ),
                "lease_liabilities": balance_value(period, "lease_liabilities"),
                "current_assets": balance_value(period, "current_assets"),
                "current_liabilities": balance_value(
                    period, "current_liabilities"
                ),
                "cash_and_cash_equivalents": (
                    balance_value(period, "cash_and_cash_equivalents")
                    or balance_value(period, "cash_and_bank")
                    or balance_value(period, "cash_bank")
                ),
                "short_term_investments": balance_value(
                    period, "short_term_investments"
                ),
                "inventory": balance_value(period, "inventory"),
                "trade_receivables": (
                    balance_value(period, "trade_receivables")
                    or balance_value(period, "receivables")
                ),
                "trade_payables": balance_value(period, "trade_payables"),
            }
            income_statement = {
                "revenue": sales.get(period),
                "eps": eps.get(period),
                "ebit": (
                    pbt[period] + interest[period]
                    if period in pbt and period in interest
                    else None
                ),
                "ebitda": ebitda.get(period),
                "finance_cost": interest.get(period),
                "net_profit": net_profit.get(period),
                "depreciation": depreciation.get(period),
                "tax_paid": tax.get(period),
                "tax_rate": (
                    round(tax[period] / pbt[period], 4)
                    if period in tax
                    and period in pbt
                    and pbt[period] not in (None, 0)
                    else None
                ),
            }
            investing_value = investing_cash_flow.get(period)
            capital_expenditure = None
            cash_flow = {
                "operating_cash_flow": cash_from_operations.get(period),
                "investing_cash_flow": investing_value,
                "financing_cash_flow": financing_cash_flow.get(period),
                "capital_expenditure": capital_expenditure,
                "purchase_of_property_plant_and_equipment": (
                    balance_value(period, "purchase_of_property_plant_and_equipment")
                ),
                "purchase_of_intangible_assets": (
                    balance_value(period, "purchase_of_intangible_assets")
                ),
                "change_in_working_capital": change_in_working_capital.get(
                    period
                ),
                "income_tax_paid": (
                    upstox_cash_details.get("income_tax_paid", {}).get(period)
                    or cash_excel.get("income_tax_paid", {}).get(period)
                ),
            }
            shares = (
                upstox_balance.get("no_of_equity_shares", {}).get(period)
                or balance_excel.get("no_of_equity_shares", {}).get(period)
                or balance_excel.get("adjusted_equity_shares_in_cr", {}).get(
                    period
                )
            )
            share_information = {
                "equity_share_capital": balance_excel.get(
                    "equity_share_capital", {}
                ).get(period),
                "number_of_shares": shares,
            }
            balance_series[f"FY{period}"] = {
                "balance_sheet": balance_sheet,
                "income_statement": income_statement,
                "cash_flow": cash_flow,
                "share_information": share_information,
            }

        quarterly_period_values = {}
        for period in sorted(set(quarter_revenue)):
            quarterly_period_values[
                f"Q{((int(period.split('-')[1]) - 1) // 3) + 1}_"
                f"FY{period.split('-')[0]}"
            ] = {
                "income_statement": {
                    "revenue": quarter_revenue.get(period),
                }
            }

        missing_fields = []
        for period, sections in balance_series.items():
            for section_name, fields in sections.items():
                for field_name, value in fields.items():
                    if value is None:
                        missing_fields.append(
                            f"{period}.{section_name}.{field_name}"
                        )

        market_data = self.collect_market_data(resolved_isin)
        if (
            market_data.get("current_price") is None
            and excel_historical_prices
        ):
            market_data = {
                "current_price": excel_historical_prices[-1]["close"],
                "historical_prices": excel_historical_prices,
                "instrument_key": None,
                "status": "available_from_screener",
            }
        if market_data.get("status") == "unavailable" and market_data.get("error"):
            provider_errors["market_data"] = market_data["error"]
        source_conflicts = find_conflicts(
            upstox_income.get("sales", {}),
            annual_excel.get("sales", {}),
            metric="sales",
        )
        source_conflicts.extend(net_profit_conflicts)

        return {
            "company": {
                "name": company_name,
                "isin": resolved_isin,
                "source_file": "Screener export",
            },
            "revenue_growth": {
                "annual_growth": annual_growth["sales"],
                "latest_annual_growth": self.calculations.latest({
                    item["period"]: item["growth_percent"]
                    for item in annual_growth["sales"]
                }),
                "3_year_cagr": self.calculations.cagr_from_series(sales, 3),
                "5_year_cagr": self.calculations.cagr_from_series(sales, 5),
                "10_year_cagr": self.calculations.cagr_from_series(sales, 10),
                "quarterly_yoy_growth": quarterly_yoy,
                "quarterly_qoq_growth": quarterly_qoq,
                "consistency": {
                    "metric": "percentage_of_positive_annual_growth_years",
                    "value_percent": self.calculations.positive_growth_percentage(
                        annual_growth["sales"]
                    ),
                },
                "period_values": sales,
                "sources": sales_sources,
            },
            "profitability": {
                "net_profit_growth": annual_growth["net_profit"],
                "operating_profit_growth": annual_growth["operating_profit"],
                "ebitda_growth": annual_growth["ebitda"],
                "eps_growth": annual_growth["eps"],
                "gross_profit_margin": gross_margin,
                "operating_profit_margin": operating_margin,
                "ebitda_margin": ebitda_margin,
                "net_profit_margin": net_margin,
                "period_values": {
                    "sales": sales,
                    "net_profit": net_profit,
                    "operating_profit": operating_profit,
                    "ebitda": ebitda,
                    "eps": eps,
                    "gross_profit": gross_profit,
                },
                "sources": {
                    "sales": sales_sources,
                    "net_profit": net_profit_sources,
                    "operating_profit": operating_profit_sources,
                    "ebitda": {
                        period: "calculated"
                        for period in ebitda
                    },
                    "eps": eps_sources,
                },
            },
            "return_ratios": {
                "roe": roe,
                "roce": roce,
                "roa": roa,
                "sources": {
                    "roe": equity_sources,
                    "roce": {
                        **equity_sources,
                        **borrowings_sources,
                        **pbt_sources,
                        **interest_sources,
                    },
                    "roa": {
                        **total_assets_sources,
                        **net_profit_sources,
                    },
                },
            },
            "quarterly_revenue": {
                "period_values": quarter_revenue,
                "sources": quarter_revenue_sources,
            },
            "quarterly": {
                "revenue": quarter_revenue,
                "operating_profit": {
                    period: value
                    for period, value in self._merge_series(
                        upstox_quarters,
                        quarter_excel,
                        "operating_profit",
                    )[0].items()
                },
                "net_profit": quarter_net_profit,
                "eps": quarter_eps,
                "ebitda": {},
                "sources": {
                    "revenue": quarter_revenue_sources,
                    "net_profit": quarter_net_profit_sources,
                    "eps": quarter_eps_sources,
                },
            },
            "market_data": market_data,
            "ttm": quarter_ttm,
            "source_conflicts": source_conflicts,
            "metric_observations": {
                "net_profit": net_profit_observations,
            },
            "financial_health": {
                "company": {
                    "symbol": company_hint or resolved_isin,
                    "company_name": company_name,
                    "isin": resolved_isin,
                    "industry": None,
                    "reporting_basis": "CONSOLIDATED",
                    "currency": "INR",
                    "unit": "CRORE",
                },
                "annual": balance_series,
                "quarterly": quarterly_period_values,
                "data_quality": {
                    "sources": ["UPSTOX", "SCREENER"],
                    "reporting_basis": "CONSOLIDATED",
                    "unit": "INR_CRORE",
                    "conflicts": source_conflicts,
                    "missing_fields": missing_fields,
                    "warnings": (
                        [
                            "Actual capital expenditure is not mapped; "
                            "negative investing cash flow is not used as CapEx.",
                        ]
                        if any(
                            period.get("cash_flow", {}).get("capital_expenditure")
                            is None
                            for period in balance_series.values()
                        )
                        else []
                    ),
                    "provider_errors": provider_errors,
                },
            },
            "provider_errors": provider_errors,
        }