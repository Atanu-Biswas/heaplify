from typing import Any
from datetime import date
from calendar import monthrange
from urllib.parse import quote

import requests


from ...interfaces.financial_data_provider import (
    FinancialDataProvider
)


class UpstoxProvider(FinancialDataProvider):

    def __init__(
        self,
        access_token: str,
        base_url: str,
        historical_base_url: str = "https://api.upstox.com/v3"
    ):

        if not access_token:
            raise ValueError("Upstox access token is required")

        self.base_url = base_url.rstrip("/")
        self.historical_base_url = historical_base_url.rstrip("/")

        self.session = requests.Session()

        self.session.headers.update({
            "Accept": "application/json",
            "Authorization": f"Bearer {access_token}"
        })

    def _get(
        self,
        endpoint: str,
        params: dict[str, Any] | None = None,
        base_url: str | None = None
    ) -> dict[str, Any]:

        url = f"{(base_url or self.base_url).rstrip('/')}{endpoint}"

        try:
            response = self.session.get(
                url,
                params=params,
                timeout=(5, 30)
            )

            response.raise_for_status()

            result = response.json()

            if result.get("status") == "error":
                raise RuntimeError(
                    f"Upstox API returned an error: {result}"
                )

            return result

        except requests.exceptions.HTTPError as exc:

            status_code = (
                exc.response.status_code
                if exc.response is not None
                else "unknown"
            )

            response_body = (
                exc.response.text
                if exc.response is not None
                else "No response body"
            )

            raise RuntimeError(
                f"Upstox API HTTP error ({status_code}): "
                f"{response_body}"
            ) from exc

        except requests.exceptions.RequestException as exc:

            raise RuntimeError(
                f"Failed to communicate with Upstox: {exc}"
            ) from exc

        except ValueError as exc:

            raise RuntimeError(
                "Upstox returned an invalid JSON response"
            ) from exc

    # --------------------------------------------------
    # Historical Market Data - V3
    # --------------------------------------------------

    def get_historical_data(
        self,
        instrument_key: str,
        unit: str = "days",
        interval: int = 1,
        from_date: date | None = None,
        to_date: date | None = None
    ) -> dict[str, Any]:

        if not instrument_key:
            raise ValueError("Instrument key is required")

        if unit not in ("minutes", "hours", "days", "weeks", "months"):
            raise ValueError(
                "Invalid unit. Use minutes, hours, days, weeks or months."
            )

        if unit == "minutes" and not 1 <= interval <= 300:
            raise ValueError("Minute interval must be between 1 and 300")

        if unit == "hours" and not 1 <= interval <= 5:
            raise ValueError("Hour interval must be between 1 and 5")

        if unit in ("days", "weeks", "months") and interval != 1:
            raise ValueError(
                f"Interval must be 1 for {unit}"
            )

        to_date = to_date or date.today()

        if from_date is None:
            try:
                from_date = date(
                    to_date.year - 10,
                    to_date.month,
                    to_date.day
                )
            except ValueError:
                # Handle leap-day dates when subtracting 10 years.
                from_date = date(
                    to_date.year - 10,
                    to_date.month,
                    monthrange(to_date.year - 10, to_date.month)[1]
                )

        if from_date > to_date:
            raise ValueError("from_date cannot be after to_date")

        if unit == "days":
            earliest_allowed = date(
                to_date.year - 10,
                to_date.month,
                min(
                    to_date.day,
                    monthrange(to_date.year - 10, to_date.month)[1]
                )
            )

            if from_date < earliest_allowed:
                raise ValueError(
                    "Daily historical data supports a maximum "
                    "retrieval window of 10 years per request."
                )

        if unit in ("minutes", "hours") and from_date < date(2022, 1, 1):
            raise ValueError(
                "Upstox V3 intraday historical data is available "
                "from January 2022."
            )

        encoded_key = quote(instrument_key, safe="")

        endpoint = (
            f"/historical-candle/"
            f"{encoded_key}/"
            f"{unit}/"
            f"{interval}/"
            f"{to_date.isoformat()}/"
            f"{from_date.isoformat()}"
        )

        return self._get(
            endpoint=endpoint,
            base_url=self.historical_base_url
        )

    # --------------------------------------------------
    # Financial Statements
    # --------------------------------------------------

    def _validate_statement_type(self, statement_type: str):

        if statement_type not in ("consolidated", "standalone"):
            raise ValueError(
                "statement_type must be 'consolidated' or 'standalone'"
            )

    def get_income_statement(
        self,
        isin: str,
        statement_type: str = "consolidated",
        time_period: str = "yearly"
    ) -> dict[str, Any]:

        self._validate_statement_type(statement_type)

        if time_period not in ("yearly", "quarterly"):
            raise ValueError(
                "time_period must be 'yearly' or 'quarterly'"
            )

        endpoint = f"/fundamentals/{isin}/income-statement"

        params = {
            "type": statement_type,
            "time_period": time_period,
            "fs": "true"
        }

        return self._get(endpoint, params)

    def get_balance_sheet(
        self,
        isin: str,
        statement_type: str = "consolidated"
    ) -> dict[str, Any]:

        self._validate_statement_type(statement_type)

        endpoint = f"/fundamentals/{isin}/balance-sheet"

        params = {
            "type": statement_type,
            "fs": "true"
        }

        return self._get(endpoint, params)

    def get_cash_flow(
        self,
        isin: str,
        statement_type: str = "consolidated"
    ) -> dict[str, Any]:

        self._validate_statement_type(statement_type)

        endpoint = f"/fundamentals/{isin}/cash-flow"

        params = {
            "type": statement_type,
            "fs": "true"
        }

        return self._get(endpoint, params)