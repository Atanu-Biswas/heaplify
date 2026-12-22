from __future__ import annotations

from datetime import date
import re
from statistics import median
from typing import Iterable


class ValuationCalculations:
    @staticmethod
    def _metric_record(
        *,
        metric: str,
        value: float | None,
        unit: str,
        period: object,
        data_status: str,
        calculation_status: str,
        validation_status: str,
        comparability_status: str,
        source: str | None = None,
        reporting_basis: str = "UNVERIFIED",
        metric_definition: str | None = None,
        limitations: list[str] | None = None,
        warnings: list[str] | None = None,
        formula_version: str = "1.0",
    ) -> dict:
        return {
            "metric": metric,
            "value": value,
            "unit": unit,
            "period": period,
            "formula_version": formula_version,
            "data_status": data_status,
            "calculation_status": calculation_status,
            "validation_status": validation_status,
            "comparability_status": comparability_status,
            "interpretation_status": (
                "limited"
                if validation_status != "validated"
                or comparability_status != "comparable"
                else "usable"
            ),
            "source_metadata": {
                "source": source,
                "reporting_basis": reporting_basis,
            },
            "metric_definition": metric_definition,
            "limitations": limitations or [],
            "warnings": warnings or [],
        }
    @classmethod
    def calculate(
        cls,
        market_data: dict,
        annual: dict,
        assumptions: dict,
    ) -> dict:
        market_values = cls.market_values(market_data, annual)
        relative = cls.relative_valuation(
            annual,
            market_values,
            market_data.get("historical_prices", []) or [],
        )
        historical = cls.historical_valuation(
            annual,
            market_data.get("historical_prices", []) or [],
            relative["current"]["P/E"],
        )
        dcf = cls.dcf(annual, market_values, assumptions)
        return {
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

    @staticmethod
    def _number(value: object) -> float | None:
        if value in (None, ""):
            return None
        try:
            result = float(value)
            return result if result == result else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _ratio(numerator: float | None, denominator: float | None) -> float | None:
        if numerator is None or denominator in (None, 0):
            return None
        return round(numerator / denominator, 4)

    @classmethod
    def market_values(cls, market_data: dict, annual: dict) -> dict:
        latest_period = sorted(annual)[-1] if annual else None
        latest = annual.get(latest_period, {}) if latest_period else {}
        price = cls._number(market_data.get("current_price"))
        shares = cls._number(
            market_data.get("shares_outstanding")
            or latest.get("share_information", {}).get("number_of_shares")
        )
        market_cap = (
            (price * shares) / 10_000_000
            if price is not None and shares is not None
            else None
        )

        balance = latest.get("balance_sheet", {})
        income = latest.get("income_statement", {})
        debt = cls._number(balance.get("total_debt"))
        cash = cls._number(balance.get("cash_and_cash_equivalents"))
        net_debt = (
            debt - cash
            if debt is not None and cash is not None
            else None
        )
        enterprise_value = (
            market_cap + net_debt
            if market_cap is not None and net_debt is not None
            else None
        )
        return {
            "current_price": price,
            "shares_outstanding": shares,
            "diluted_shares_outstanding": cls._number(
                market_data.get("diluted_shares_outstanding")
            ) or shares,
            "market_cap": market_cap,
            "total_debt": debt,
            "cash_and_cash_equivalents": cash,
            "net_debt": net_debt,
            "enterprise_value": enterprise_value,
            "latest_period": latest_period,
        }

    @classmethod
    def relative_valuation(
        cls,
        annual: dict,
        market_values: dict,
        historical_prices: Iterable[dict] | None = None,
        ttm: dict | None = None,
    ) -> dict:
        market_cap = market_values["market_cap"]
        enterprise_value = market_values["enterprise_value"]
        periods = sorted(annual)
        pe, pb, ev_ebitda, ps, ev_sales, peg = {}, {}, {}, {}, {}, {}

        observations = []
        for item in historical_prices or []:
            timestamp = item.get("timestamp") or item.get("date")
            close = cls._number(item.get("close"))
            if timestamp and close is not None:
                try:
                    observations.append(
                        (date.fromisoformat(str(timestamp)[:10]), close)
                    )
                except ValueError:
                    continue
        observations.sort(key=lambda value: value[0])

        eps_growth_values: list[float] = []
        eps_series: dict[str, float | None] = {}
        for period in periods:
            sections = annual[period]
            balance = sections.get("balance_sheet", {})
            income = sections.get("income_statement", {})
            revenue = cls._number(income.get("revenue"))
            net_profit = cls._number(income.get("net_profit"))
            ebitda = cls._number(income.get("ebitda"))
            equity = cls._number(balance.get("shareholders_equity"))
            eps = cls._number(income.get("eps"))
            eps_series[period] = eps
            period_shares = cls._number(
                sections.get("share_information", {}).get("number_of_shares")
            )
            if eps is None and net_profit is not None and period_shares:
                eps = round((net_profit * 10_000_000) / period_shares, 4)
                eps_series[period] = eps

            target_date = cls._historical_date(period)
            eligible = [item for item in observations if item[0] <= target_date]
            period_price = eligible[-1][1] if eligible else market_values["current_price"]

            if period_price is not None and eps not in (None, 0):
                pe[period] = round(period_price / eps, 4)
            else:
                period_market_cap = (
                    (period_price * period_shares) / 10_000_000
                    if period_price is not None and period_shares
                    else None
                )
                pe[period] = cls._ratio(period_market_cap, net_profit)

            period_market_cap = (
                (period_price * period_shares) / 10_000_000
                if period_price is not None and period_shares
                else None
            )
            period_net_debt = (
                cls._number(balance.get("total_debt")) - cls._number(
                    balance.get("cash_and_cash_equivalents")
                )
                if cls._number(balance.get("total_debt")) is not None
                and cls._number(balance.get("cash_and_cash_equivalents")) is not None
                else None
            )
            period_enterprise_value = (
                period_market_cap + period_net_debt
                if period_market_cap is not None and period_net_debt is not None
                else None
            )
            pb[period] = cls._ratio(period_market_cap, equity)
            ev_ebitda[period] = cls._ratio(period_enterprise_value, ebitda)
            ps[period] = cls._ratio(period_market_cap, revenue)
            ev_sales[period] = cls._ratio(period_enterprise_value, revenue)

        current_period = periods[-1] if periods else None
        eps_by_year = {}
        for period, eps in eps_series.items():
            year = cls._period_year(period)
            if eps is not None and year:
                eps_by_year[year] = eps
        eps_years = sorted(eps_by_year)

        yoy_percent = None
        yoy_period = None
        yoy_start_period = None
        yoy_end_period = None
        if len(eps_years) >= 2:
            previous_year, latest_year = eps_years[-2], eps_years[-1]
            previous_eps = eps_by_year[previous_year]
            latest_eps = eps_by_year[latest_year]
            if previous_eps not in (None, 0):
                yoy_percent = round(
                    ((latest_eps - previous_eps) / abs(previous_eps)) * 100,
                    4,
                )
                yoy_period = f"FY{previous_year}-FY{latest_year}"
                yoy_start_period = f"FY{previous_year}"
                yoy_end_period = f"FY{latest_year}"

        def eps_cagr(target_years: int) -> dict:
            if len(eps_years) < 2:
                return {
                    "value": None,
                    "start_period": None,
                    "end_period": None,
                    "status": "unavailable",
                }
            latest_year = eps_years[-1]
            start_year = max(
                (year for year in eps_years if year <= latest_year - target_years),
                default=None,
            )
            if start_year is None:
                return {
                    "value": None,
                    "start_period": None,
                    "end_period": f"FY{latest_year}",
                    "status": "insufficient_data",
                }
            start_eps = eps_by_year[start_year]
            latest_eps = eps_by_year[latest_year]
            actual_years = latest_year - start_year
            if (
                start_eps in (None, 0)
                or latest_eps in (None, 0)
                or actual_years <= 0
                or start_eps < 0
                or latest_eps < 0
            ):
                return {
                    "value": None,
                    "start_period": f"FY{start_year}",
                    "end_period": f"FY{latest_year}",
                    "status": "unavailable",
                }
            return {
                "value": round(
                    (((latest_eps / start_eps) ** (1 / actual_years)) - 1) * 100,
                    4,
                ),
                "start_period": f"FY{start_year}",
                "end_period": f"FY{latest_year}",
                "actual_years": actual_years,
                "status": "available",
            }

        cagr_3y = eps_cagr(3)
        cagr_5y = eps_cagr(5)
        eps_growth = {
            "yoy": {
                "value": yoy_percent,
                "start_period": yoy_start_period,
                "end_period": yoy_end_period,
                "period": yoy_period,
                "method": "YOY",
                "status": "available" if yoy_percent is not None else "unavailable",
            },
            "cagr_3y": cagr_3y,
            "cagr_5y": cagr_5y,
            "basis": "annual_eps",
            "compatible_with_ttm": False,
        }

        current_eps = eps_series.get(current_period)
        ttm_eps = (ttm or {}).get("eps", {})
        if ttm_eps.get("status") == "available":
            current_eps = ttm_eps.get("value")
        ttm_net_profit = (ttm or {}).get("net_profit", {})
        ttm_revenue = (ttm or {}).get("revenue", {})
        current_price = market_values["current_price"]
        if ttm_net_profit.get("status") == "available":
            current_pe = cls._ratio(
                market_values["market_cap"],
                cls._number(ttm_net_profit.get("value")),
            )
        elif current_eps not in (None, 0) and current_price is not None:
            current_pe = round(current_price / current_eps, 4)
        else:
            current_pe = None
        current_peg = None
        latest_eps = eps_series.get(current_period)
        latest_target = cls._historical_date(current_period) if current_period else None
        latest_eligible = (
            [item for item in observations if item[0] <= latest_target]
            if latest_target
            else []
        )
        latest_historical_price = (
            latest_eligible[-1][1] if latest_eligible else None
        )
        latest_completed_valuation = {
            "period": current_period,
            "price": latest_historical_price,
            "eps": latest_eps,
            "P/E": pe.get(current_period),
            "P/B": pb.get(current_period),
            "EV/EBITDA": ev_ebitda.get(current_period),
            "P/S": ps.get(current_period),
            "EV/Sales": ev_sales.get(current_period),
        }
        current_pb = cls._ratio(
            market_values["market_cap"],
            cls._number(
                annual[current_period]["balance_sheet"].get("shareholders_equity")
            ),
        )
        current_ebitda = cls._number(
            annual[current_period]["income_statement"].get("ebitda")
        )
        current_ev_ebitda = cls._ratio(
            market_values["enterprise_value"],
            current_ebitda,
        )
        ttm_reporting_basis = (ttm or {}).get("reporting_basis", "UNVERIFIED")
        ttm_revenue_value = (
            ttm_revenue.get("value")
            if ttm_revenue.get("status") == "available"
            else None
        )
        current_ps = cls._ratio(
            market_values["market_cap"],
            ttm_revenue_value,
        )
        current_ev_sales = cls._ratio(
            market_values["enterprise_value"],
            ttm_revenue_value,
        )
        ttm_unverified = ttm_reporting_basis != "CONSOLIDATED"
        pe_record = cls._metric_record(
            metric="P_E",
            value=current_pe,
            unit="MULTIPLE",
            period=ttm_net_profit.get("periods"),
            data_status="available" if current_pe is not None else "missing",
            calculation_status="calculated" if current_pe is not None else "not_calculated",
            validation_status="provisional",
            comparability_status="not_comparable" if ttm_unverified else "partially_verified",
            source="SCREENER",
            reporting_basis=ttm_reporting_basis,
            metric_definition="market_capitalization_over_ttm_net_profit",
            limitations=[
                "TTM reporting basis is unverified",
                "TTM EPS is calculated using latest share count rather than weighted-average diluted shares",
            ],
            warnings=["Historical and TTM net-profit definitions may not be comparable"],
        )
        pb_record = cls._metric_record(
            metric="P_B",
            value=current_pb,
            unit="MULTIPLE",
            period=current_period,
            data_status="available" if current_pb is not None else "missing",
            calculation_status="calculated" if current_pb is not None else "not_calculated",
            validation_status="provisional",
            comparability_status="partially_verified",
            source="SCREENER",
            reporting_basis="CONSOLIDATED",
            metric_definition="market_capitalization_over_shareholders_equity",
            limitations=["Minority-interest and equity-definition treatment requires validation"],
        )
        ev_ebitda_record = cls._metric_record(
            metric="EV_EBITDA",
            value=current_ev_ebitda,
            unit="MULTIPLE",
            period=current_period,
            data_status="available" if current_ev_ebitda is not None else "missing",
            calculation_status="calculated" if current_ev_ebitda is not None else "not_calculated",
            validation_status="provisional",
            comparability_status="partially_verified",
            source="SCREENER",
            reporting_basis="CONSOLIDATED",
            metric_definition="enterprise_value_over_ebitda",
            limitations=["EBITDA definition and lease/minority-interest treatment require validation"],
        )
        ps_record = cls._metric_record(
            metric="P_S",
            value=current_ps,
            unit="MULTIPLE",
            period=ttm_revenue.get("periods"),
            data_status="available" if current_ps is not None else "missing",
            calculation_status="calculated" if current_ps is not None else "not_calculated",
            validation_status="provisional",
            comparability_status="not_comparable" if ttm_unverified else "partially_verified",
            source="SCREENER",
            reporting_basis=ttm_reporting_basis,
            metric_definition="market_capitalization_over_ttm_revenue",
            limitations=["TTM reporting basis is unverified"],
        )
        ev_sales_record = cls._metric_record(
            metric="EV_SALES",
            value=current_ev_sales,
            unit="MULTIPLE",
            period=ttm_revenue.get("periods"),
            data_status="available" if current_ev_sales is not None else "missing",
            calculation_status="calculated" if current_ev_sales is not None else "not_calculated",
            validation_status="provisional",
            comparability_status="not_comparable" if ttm_unverified else "partially_verified",
            source="SCREENER",
            reporting_basis=ttm_reporting_basis,
            metric_definition="enterprise_value_over_ttm_revenue",
            limitations=["TTM reporting basis is unverified", "Enterprise-value debt/cash treatment requires validation"],
        )
        peg_record = cls._metric_record(
            metric="PEG",
            value=None,
            unit="MULTIPLE",
            period=None,
            data_status="missing",
            calculation_status="not_calculated",
            validation_status="unverified",
            comparability_status="not_comparable",
            source="ANNUAL_EPS_AND_TTM_P_E",
            reporting_basis="MIXED",
            metric_definition="TTM_P_E_over_validated_TTM_EPS_growth",
            limitations=["No validated TTM EPS growth period is available"],
        )

        return {
            "annual": {
                "P/E": pe,
                "P/B": pb,
                "EV/EBITDA": ev_ebitda,
                "P/S": ps,
                "EV/Sales": ev_sales,
            },
            "current": {
                "period": (
                    {
                        "start": ttm_net_profit.get("periods", [None])[0]
                        if ttm_net_profit.get("periods")
                        else None,
                        "end": ttm_net_profit.get("periods", [None])[-1]
                        if ttm_net_profit.get("periods")
                        else None,
                        "quarters": ttm_net_profit.get("periods", []),
                    }
                    if ttm_net_profit.get("status") == "available"
                    else current_period
                ),
                "basis": (
                    "TTM"
                    if (
                        ttm_net_profit.get("status") == "available"
                        and ttm_revenue.get("status") == "available"
                        and ttm_eps.get("status") == "available"
                    )
                    else "latest_completed_annual_proxy"
                ),
                "TTM_status": (
                    "available"
                    if (
                        ttm_net_profit.get("status") == "available"
                        and ttm_revenue.get("status") == "available"
                        and ttm_eps.get("status") == "available"
                    )
                    else "unavailable"
                ),
                "TTM_period": (
                    {
                        "start": ttm_net_profit.get("periods", [None])[0]
                        if ttm_net_profit.get("periods")
                        else None,
                        "end": ttm_net_profit.get("periods", [None])[-1]
                        if ttm_net_profit.get("periods")
                        else None,
                    }
                    if ttm_net_profit.get("status") == "available"
                    else None
                ),
                "TTM_sources": {
                    "revenue": ttm_revenue.get("source"),
                    "net_profit": ttm_net_profit.get("source"),
                    "EPS": ttm_eps.get("source"),
                    "EPS_method": ttm_eps.get("method"),
                    "EPS_status": (
                        "provisional"
                        if ttm_eps.get("method")
                        else ttm_eps.get("status")
                    ),
                },
                "P/E": current_pe,
                "P/B": current_pb,
                "EV/EBITDA": current_ev_ebitda,
                "P/S": current_ps,
                "EV/Sales": current_ev_sales,
                "PEG": current_peg,
            },
            "metric_validation": {
                "P_E": pe_record,
                "P_B": pb_record,
                "EV_EBITDA": ev_ebitda_record,
                "P_S": ps_record,
                "EV_SALES": ev_sales_record,
                "PEG": peg_record,
            },
            "latest_completed_valuation": latest_completed_valuation,
            "EPS_growth": eps_growth,
            "EPS_growth_percent": eps_growth["yoy"]["value"],
            "PEG": {
                "yoy": None,
                "cagr_3y": None,
                "cagr_5y": None,
                "status": "unavailable",
                "reason": (
                    "Annual EPS growth is not comparable with TTM EPS "
                    "growth; no validated TTM growth period is available."
                ),
            },
            "PEG_status": "unavailable: TTM EPS growth period is unavailable",
        }

    @staticmethod
    def _period_year(period: str) -> int:
        match = re.search(r"(19|20)\d{2}", str(period))
        return int(match.group(0)) if match else 0

    @staticmethod
    def _historical_date(period: str) -> date:
        year = ValuationCalculations._period_year(period)
        if year:
            return date(year, 3, 31)
        return date.today()

    @classmethod
    def historical_valuation(
        cls,
        annual: dict,
        historical_prices: Iterable[dict],
        current_pe: float | None = None,
        window_start_year: int = 2022,
        window_end_year: int = 2026,
        minimum_observations: int = 5,
    ) -> dict:
        observations = []
        for item in historical_prices:
            timestamp = item.get("timestamp") or item.get("date")
            close = cls._number(item.get("close"))
            if timestamp and close is not None:
                try:
                    observations.append((date.fromisoformat(str(timestamp)[:10]), close))
                except ValueError:
                    continue
        observations.sort(key=lambda value: value[0])

        history = {}
        pe_values, pb_values, ev_values, ps_values, ev_sales_values = [], [], [], [], []
        for period in sorted(annual):
            period_year = cls._period_year(period)
            if period_year < window_start_year or period_year > window_end_year:
                continue
            sections = annual[period]
            balance = sections.get("balance_sheet", {})
            income = sections.get("income_statement", {})
            shares = cls._number(
                sections.get("share_information", {}).get("number_of_shares")
            )
            net_profit = cls._number(income.get("net_profit"))
            eps = cls._number(income.get("eps"))
            if eps is None and net_profit is not None and shares:
                eps = round((net_profit * 10_000_000) / shares, 4)
            equity = cls._number(balance.get("shareholders_equity"))
            ebitda = cls._number(income.get("ebitda"))
            debt = cls._number(balance.get("total_debt"))
            cash = cls._number(balance.get("cash_and_cash_equivalents"))

            price = None
            target_date = cls._historical_date(period)
            eligible = [item for item in observations if item[0] <= target_date]
            if eligible:
                price = eligible[-1][1]

            market_cap = (
                (price * shares) / 10_000_000
                if price is not None and shares is not None
                else None
            )
            enterprise_value = (
                market_cap + (debt or 0) - (cash or 0)
                if market_cap is not None and debt is not None and cash is not None
                else None
            )
            pe = (
                round(price / eps, 4)
                if price is not None and eps not in (None, 0)
                else None
            )
            pe_reason = None
            if pe is None:
                if net_profit is None:
                    pe_reason = "validated_attributable_net_profit_unavailable"
                elif eps is None:
                    pe_reason = "validated_eps_unavailable"
                elif price is None:
                    pe_reason = "historical_price_unavailable"
            pb = cls._ratio(market_cap, equity)
            ev_ebitda = cls._ratio(enterprise_value, ebitda)
            revenue = cls._number(income.get("revenue"))
            ps = cls._ratio(market_cap, revenue)
            ev_sales = cls._ratio(enterprise_value, revenue)
            history[period] = {
                "price": price,
                "financial_period": period,
                "financial_period_end": target_date.isoformat(),
                "results_publication_date": None,
                "valuation_price_date": (
                    eligible[-1][0].isoformat()
                    if eligible
                    else None
                ),
                "financial_data_available_at_valuation_date": False,
                "look_ahead_bias_status": "unknown",
                "P_E_status": "insufficient_data" if pe is None else "available",
                "P_E_reason": pe_reason,
                "P/E": pe,
                "P/B": pb,
                "EV/EBITDA": ev_ebitda,
                "P/S": ps,
                "EV/Sales": ev_sales,
            }
            if pe is not None:
                pe_values.append(pe)
            if pb is not None:
                pb_values.append(pb)
            if ev_ebitda is not None:
                ev_values.append(ev_ebitda)
            if ps is not None:
                ps_values.append(ps)
            if ev_sales is not None:
                ev_sales_values.append(ev_sales)

        recent_pe = pe_values
        recent_pb = pb_values
        recent_ev = ev_values
        recent_ps = ps_values
        recent_ev_sales = ev_sales_values
        pe_summary = cls._summary(recent_pe)
        premium_discount = None
        historical_pe = pe_summary["average"]
        if (
            current_pe is not None
            and historical_pe not in (None, 0)
            and pe_summary["count"] >= minimum_observations
        ):
            premium_discount = round(
                ((current_pe - historical_pe) / historical_pe) * 100,
                4,
            )
        latest_period = sorted(history)[-1] if history else None
        latest_annual_pe = (
            history[latest_period]["P/E"] if latest_period else None
        )
        latest_annual_premium = None
        if (
            latest_annual_pe is not None
            and historical_pe not in (None, 0)
            and pe_summary["count"] >= minimum_observations
        ):
            latest_annual_premium = round(
                ((latest_annual_pe - historical_pe) / historical_pe) * 100,
                4,
            )
        return {
            "publication_date_validation": {
                "status": "not_verified",
                "look_ahead_bias_status": "unknown",
                "warning": "Results publication dates are unavailable; historical comparisons are not verified point-in-time valuations.",
            },
            "window": {
                "start_period": f"FY{window_start_year}",
                "end_period": f"FY{window_end_year}",
                "required_observations": minimum_observations,
                "status": (
                    "available"
                    if pe_summary["count"] >= minimum_observations
                    else "insufficient_data"
                ),
            },
            "by_period": history,
            "five_year": {
                "P/E": pe_summary,
                "P/B": cls._summary(recent_pb),
                "EV/EBITDA": cls._summary(recent_ev),
                "P/S": cls._summary(recent_ps),
                "EV/Sales": cls._summary(recent_ev_sales),
            },
            "current_vs_historical": {
                "current_P/E": current_pe,
                "historical_average_P/E": historical_pe,
                "premium_discount_percent": premium_discount,
            },
            "latest_completed_vs_historical": {
                "period": latest_period,
                "latest_completed_P/E": latest_annual_pe,
                "historical_average_P/E": historical_pe,
                "premium_discount_percent": latest_annual_premium,
            },
        }

    @staticmethod
    def _summary(values: list[float]) -> dict:
        if not values:
            return {
                "average": None,
                "median": None,
                "minimum": None,
                "maximum": None,
                "count": 0,
                "status": "insufficient_data",
            }
        return {
            "average": round(sum(values) / len(values), 4),
            "median": round(median(values), 4),
            "minimum": round(min(values), 4),
            "maximum": round(max(values), 4),
            "count": len(values),
            "status": "available" if len(values) == 5 else "insufficient_data",
        }

    @classmethod
    def dcf(cls, annual: dict, market_values: dict, assumptions: dict) -> dict:
        periods = sorted(annual)
        if not periods:
            return {
                "scenarios": {},
                "status": "provisional",
                "calculation_status": "invalid: missing financial periods",
                "missing_fields": ["financial_periods"],
            }
        latest = annual[periods[-1]]
        income = latest.get("income_statement", {})
        balance = latest.get("balance_sheet", {})
        cash = latest.get("cash_flow", {})
        base_revenue = cls._number(income.get("revenue"))
        if base_revenue is None:
            return {
                "scenarios": {},
                "status": "provisional",
                "calculation_status": "invalid: latest revenue is missing",
                "missing_fields": ["revenue"],
            }

        missing_fields = []
        if cls._number(balance.get("cash_and_cash_equivalents")) is None:
            missing_fields.append("cash_and_cash_equivalents")
        if cls._number(market_values.get("net_debt")) is None:
            missing_fields.append("net_debt")
        if cls._number(cash.get("capital_expenditure")) is None:
            missing_fields.append("capital_expenditure")
        if cls._number(income.get("depreciation")) is None:
            missing_fields.append("depreciation")
        supplied_tax_rates = [
            cls._number(assumptions.get(f"{case_name}_case", {}).get("tax_rate"))
            for case_name in ("bear", "base", "bull")
        ]
        if (
            cls._number(income.get("tax_rate")) is None
            and not any(value is not None for value in supplied_tax_rates)
        ):
            missing_fields.append("tax_rate")
        if cls._number(cash.get("change_in_working_capital")) is None:
            missing_fields.append("change_in_working_capital")
        if missing_fields:
            return {
                "method": "FCFF",
                "scenarios": {},
                "status": "provisional",
                "calculation_status": "invalid: required DCF inputs are unavailable",
                "missing_fields": sorted(set(missing_fields)),
            }

        forecast_years = cls._number(assumptions.get("forecast_years"))
        forecast_years = int(forecast_years) if forecast_years is not None else 5
        forecast_years = max(1, forecast_years)
        assumption_errors = []
        if forecast_years < 1:
            assumption_errors.append("forecast_years must be positive")
        for case_name in ("bear", "base", "bull"):
            case = assumptions.get(f"{case_name}_case", {})
            wacc = cls._number(case.get("wacc"))
            terminal_growth = cls._number(case.get("terminal_growth"))
            if wacc is not None and wacc <= 0:
                assumption_errors.append(f"{case_name}: WACC must be positive")
            if terminal_growth is not None and terminal_growth < 0:
                assumption_errors.append(
                    f"{case_name}: terminal growth must be non-negative"
                )
            if (
                wacc is not None
                and terminal_growth is not None
                and wacc <= terminal_growth
            ):
                assumption_errors.append(
                    f"{case_name}: WACC must exceed terminal growth"
                )
        if assumption_errors:
            return {
                "method": "FCFF",
                "scenarios": {},
                "status": "provisional",
                "calculation_status": "invalid: DCF assumptions failed validation",
                "assumption_errors": sorted(set(assumption_errors)),
            }
        scenarios = {}
        for case_name in ("bear", "base", "bull"):
            case = assumptions.get(f"{case_name}_case", {})
            revenue_growth = cls._number(case.get("revenue_growth"))
            ebit_margin = cls._number(case.get("ebit_margin"))
            wacc = cls._number(case.get("wacc"))
            terminal_growth = cls._number(case.get("terminal_growth"))
            if None in (revenue_growth, ebit_margin, wacc, terminal_growth):
                scenarios[case_name] = {
                    "status": "unavailable: incomplete DCF assumptions"
                }
                continue
            if wacc <= terminal_growth:
                scenarios[case_name] = {
                    "status": "unavailable: WACC must exceed terminal growth"
                }
                continue

            revenue = base_revenue
            discounted_fcff = 0.0
            final_fcff = None
            tax_rate = cls._number(latest.get("income_statement", {}).get("tax_rate"))
            if tax_rate is None:
                tax_rate = cls._number(case.get("tax_rate"))
            depreciation = cls._number(income.get("depreciation"))
            cash_flow = latest.get("cash_flow", {})
            capital_expenditure = cls._number(cash_flow.get("capital_expenditure"))
            change_in_working_capital = cls._number(
                cash_flow.get("change_in_working_capital")
            )
            adjustment = (
                (depreciation or 0)
                - (capital_expenditure or 0)
                - (change_in_working_capital or 0)
            )
            for year in range(1, forecast_years + 1):
                revenue *= 1 + revenue_growth
                ebit = revenue * ebit_margin
                fcff = ebit * (1 - tax_rate) + adjustment
                discounted_fcff += fcff / ((1 + wacc) ** year)
                final_fcff = fcff

            terminal_value = (
                final_fcff * (1 + terminal_growth) / (wacc - terminal_growth)
                if final_fcff is not None
                else None
            )
            discounted_terminal = (
                terminal_value / ((1 + wacc) ** forecast_years)
                if terminal_value is not None
                else None
            )
            enterprise_value = discounted_fcff + (
                discounted_terminal or 0
            )
            net_debt = cls._number(market_values.get("net_debt"))
            equity_value = enterprise_value - (net_debt or 0)
            shares = cls._number(market_values["diluted_shares_outstanding"])
            per_share = (
                (equity_value * 10_000_000) / shares
                if shares not in (None, 0)
                else None
            )
            current_price = cls._number(market_values["current_price"])
            upside = (
                ((per_share - current_price) / current_price) * 100
                if per_share is not None and current_price not in (None, 0)
                else None
            )
            scenarios[case_name] = {
                "assumptions": {
                    "revenue_growth": revenue_growth,
                    "ebit_margin": ebit_margin,
                    "wacc": wacc,
                    "terminal_growth": terminal_growth,
                    "forecast_years": forecast_years,
                    "source": case.get("source", "unvalidated"),
                    "confidence": case.get("confidence", "not_validated"),
                    "rationale": case.get("rationale"),
                },
                "enterprise_value": round(enterprise_value, 4),
                "equity_value": round(equity_value, 4),
                "intrinsic_value_per_share": (
                    round(per_share, 4) if per_share is not None else None
                ),
                "upside_downside_percent": (
                    round(upside, 4) if upside is not None else None
                ),
            }
        sensitivity = []
        base = assumptions.get("base_case", {})
        base_wacc = cls._number(base.get("wacc"))
        base_terminal = cls._number(base.get("terminal_growth"))
        base_growth = cls._number(base.get("revenue_growth"))
        base_margin = cls._number(base.get("ebit_margin"))
        if None not in (
            base_wacc,
            base_terminal,
            base_growth,
            base_margin,
        ):
            tax_rate = cls._number(
                latest.get("income_statement", {}).get("tax_rate")
            )
            if tax_rate is None:
                tax_rate = cls._number(base.get("tax_rate"))
            if tax_rate is not None:
                for wacc_delta in (-0.02, 0, 0.02):
                    wacc = base_wacc + wacc_delta
                    for terminal_delta in (-0.01, 0, 0.01):
                        terminal_growth = base_terminal + terminal_delta
                        if wacc <= 0 or terminal_growth < 0 or wacc <= terminal_growth:
                            continue
                        revenue = base_revenue
                        pv_fcff = 0.0
                        final_fcff = None
                        for year in range(1, forecast_years + 1):
                            revenue *= 1 + base_growth
                            ebit = revenue * base_margin
                            fcff = (
                                ebit * (1 - tax_rate)
                                + (cls._number(income.get("depreciation")) or 0)
                                - (
                                    cls._number(
                                        latest.get("cash_flow", {}).get(
                                            "capital_expenditure"
                                        )
                                    )
                                    or 0
                                )
                                - (
                                    cls._number(
                                        latest.get("cash_flow", {}).get(
                                            "change_in_working_capital"
                                        )
                                    )
                                    or 0
                                )
                            )
                            pv_fcff += fcff / ((1 + wacc) ** year)
                            final_fcff = fcff
                        terminal_value = (
                            final_fcff * (1 + terminal_growth)
                            / (wacc - terminal_growth)
                        )
                        enterprise_value = pv_fcff + (
                            terminal_value / ((1 + wacc) ** forecast_years)
                        )
                        equity_value = enterprise_value - (
                            cls._number(market_values.get("net_debt")) or 0
                        )
                        shares = cls._number(
                            market_values["diluted_shares_outstanding"]
                        )
                        per_share = (
                            (equity_value * 10_000_000) / shares
                            if shares not in (None, 0)
                            else None
                        )
                        sensitivity.append({
                            "wacc": round(wacc, 4),
                            "terminal_growth": round(terminal_growth, 4),
                            "intrinsic_value_per_share": (
                                round(per_share, 4)
                                if per_share is not None
                                else None
                            ),
                        })
        return {
            "method": "FCFF",
            "scenarios": scenarios,
            "sensitivity": sensitivity,
            "status": "calculated",
        }
