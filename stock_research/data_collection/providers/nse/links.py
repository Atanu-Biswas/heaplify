from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

INDIA_TIME = timezone(timedelta(hours=5, minutes=30))

CORPORATE_GOVERNANCE_TEMPLATE = (
    "https://www.nseindia.in/api/integrated-filing-results"
    "?index=equities"
    "&from_date={from_date}"
    "&to_date={to_date}"
    "&issuer={symbol}"
    "&period_ended=all"
    "&type=Integrated%20Filing-%20Governance"
    "&csv=true"
)

# NSE also accepts an "issuer" (company name) here, but the symbol alone returns
# the same rows, so callers do not need to know the company name.
SHAREHOLDING_PATTERN_TEMPLATE = (
    "https://www.nseindia.in/api/corporate-share-holdings-master"
    "?index=equities"
    "&from_date={from_date}"
    "&to_date={to_date}"
    "&symbol={symbol}"
    "&csv=true"
)

# One row per financial year; from_date and to_date filter on the submission date.
# "bussiness-sustainabilitiy" is NSE's own spelling.
BUSINESS_RESPONSIBILITY_TEMPLATE = (
    "https://www.nseindia.in/api/corporate-bussiness-sustainabilitiy"
    "?index=equities"
    "&from_date={from_date}"
    "&to_date={to_date}"
    "&symbol={symbol}"
    "&csv=true"
)

# The quarterly financial results. Only the standalone filing of a half-year contains the
# related-party transactions. Without "symbol", NSE returns every company.
RELATED_PARTY_TRANSACTIONS_TEMPLATE = (
    "https://www.nseindia.in/api/integrated-filing-results"
    "?index=equities"
    "&from_date={from_date}"
    "&to_date={to_date}"
    "&symbol={symbol}"
    "&period_ended=all"
    "&type=Integrated%20Filing-%20Financials"
    "&csv=true"
)

# Backward-compatible template name.
CORPORATE_GOVERNANCE = CORPORATE_GOVERNANCE_TEMPLATE


def _normalize_date(value: date | datetime | str) -> tuple[date, str]:
    if isinstance(value, datetime):
        parsed = value.date()
    elif isinstance(value, date):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("Date cannot be empty")
        parsed = None
        for date_format in ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
            try:
                parsed = datetime.strptime(text, date_format).date()
                break
            except ValueError:
                continue
        if parsed is None:
            raise ValueError(
                f"Invalid date {value!r}; use DD-MM-YYYY or YYYY-MM-DD"
            )
    else:
        raise TypeError("Date must be a date, datetime or string")

    return parsed, parsed.strftime("%d-%m-%Y")


def parse_nse_timestamp(*values: str) -> datetime | None:
    """Parse the first readable NSE time (IST).

    Accepts "19-OCT-2026 18:37:56" and, as midnight, "02-Jun-2026".
    """
    for value in values:
        for time_format in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y"):
            try:
                parsed = datetime.strptime(str(value).strip(), time_format)
            except ValueError:
                continue
            return parsed.replace(tzinfo=INDIA_TIME)
    return None


def generate_corporate_governance_link(
    symbol: str,
    from_date: date | datetime | str,
    to_date: date | datetime | str,
) -> str:
    """Generate the NSE corporate-governance CSV link for a stock symbol."""
    return generate_link(
        template=CORPORATE_GOVERNANCE_TEMPLATE,
        symbol=symbol,
        from_date=from_date,
        to_date=to_date,
    )


def generate_shareholding_pattern_link(
    symbol: str,
    from_date: date | datetime | str,
    to_date: date | datetime | str,
) -> str:
    """Generate the NSE shareholding-pattern CSV link for a stock symbol."""
    return generate_link(
        template=SHAREHOLDING_PATTERN_TEMPLATE,
        symbol=symbol,
        from_date=from_date,
        to_date=to_date,
    )


def generate_business_responsibility_link(
    symbol: str,
    from_date: date | datetime | str,
    to_date: date | datetime | str,
) -> str:
    """Generate the NSE business-responsibility (BRSR) CSV link for a stock symbol."""
    return generate_link(
        template=BUSINESS_RESPONSIBILITY_TEMPLATE,
        symbol=symbol,
        from_date=from_date,
        to_date=to_date,
    )


def generate_related_party_transactions_link(
    symbol: str,
    from_date: date | datetime | str,
    to_date: date | datetime | str,
) -> str:
    """Generate the NSE financial-results CSV link, which lists the related-party filings."""
    return generate_link(
        template=RELATED_PARTY_TRANSACTIONS_TEMPLATE,
        symbol=symbol,
        from_date=from_date,
        to_date=to_date,
    )


def generate_link(
    template: str,
    symbol: str,
    from_date: date | datetime | str,
    to_date: date | datetime | str,
    **template_values: object,
) -> str:
    """Generate an NSE link from a template using the same symbol/date normalization."""
    normalized_symbol = NSELinkUtility.normalize_symbol(symbol)
    start, formatted_start = NSELinkUtility.normalize_date(from_date)
    end, formatted_end = NSELinkUtility.normalize_date(to_date)
    if start > end:
        raise ValueError("From date cannot be after to date")

    encoded_symbol = quote(normalized_symbol, safe="")
    values = {
        "symbol": encoded_symbol,
        "SYMBOL": encoded_symbol,
        "issuer": quote(normalized_symbol, safe=""),
        "from_date": formatted_start,
        "to_date": formatted_end,
        **template_values,
    }
    try:
        return template.format(**values)
    except KeyError as exc:
        raise ValueError(
            f"NSE link template is missing value for {exc.args[0]!r}"
        ) from exc


class NSELinkUtility:
    @staticmethod
    def normalize_symbol(symbol: str) -> str:
        normalized_symbol = str(symbol or "").strip().upper()
        if not normalized_symbol:
            raise ValueError("SYMBOL cannot be empty")
        return normalized_symbol

    @staticmethod
    def normalize_date(value: date | datetime | str) -> tuple[date, str]:
        return _normalize_date(value)

    @staticmethod
    def normalize_date_range(
        from_date: date | datetime | str,
        to_date: date | datetime | str,
    ) -> tuple[str, str]:
        start, formatted_start = _normalize_date(from_date)
        end, formatted_end = _normalize_date(to_date)
        if start > end:
            raise ValueError("From date cannot be after to date")
        return formatted_start, formatted_end

    @staticmethod
    def generate_link(
        template: str,
        symbol: str,
        from_date: date | datetime | str,
        to_date: date | datetime | str,
        **template_values: object,
    ) -> str:
        return generate_link(
            symbol=symbol,
            from_date=from_date,
            to_date=to_date,
            template=template,
            **template_values,
        )

    @staticmethod
    def generate_corporate_governance_link(
        symbol: str,
        from_date: date | datetime | str,
        to_date: date | datetime | str,
    ) -> str:
        return generate_corporate_governance_link(symbol, from_date, to_date)