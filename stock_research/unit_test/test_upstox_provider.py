import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from stock_research.config.settings import settings
from stock_research.data_collection.providers.upstox.upstox_provider import (
    UpstoxProvider,
)


def main():

    provider = UpstoxProvider(
        access_token=settings.UPSTOX_ACCESS_TOKEN,
        base_url=settings.UPSTOX_BASE_URL,
        historical_base_url=settings.UPSTOX_V3_BASE_URL
    )

    # Reliance Industries
    isin = "INE002A01018"
    instrument_key = "NSE_EQ|INE002A01018"

    # --------------------------------------------------
    # Historical Market Data - 10 Years
    # --------------------------------------------------

    print("\nFetching 10 Years of Daily Historical Data...")

    historical_data = provider.get_historical_data(
        instrument_key=instrument_key,
        unit="days",
        interval=1
    )

    candles = historical_data.get("data", {}).get("candles", [])

    print(f"\nTotal candles received: {len(candles)}")

    if candles:
        print(f"First candle: {candles[-1]}")
        print(f"Last candle: {candles[0]}")

    output_path = Path("reliance_10_years_historical.json")

    with output_path.open("w", encoding="utf-8") as file:
        json.dump(historical_data, file, indent=4)

    print(f"\nHistorical data saved to: {output_path.resolve()}")

    # --------------------------------------------------
    # Income Statement
    # --------------------------------------------------

    print("\nFetching Income Statement...")

    income_statement = provider.get_income_statement(
        isin=isin,
        statement_type="consolidated",
        time_period="yearly"
    )

    print(json.dumps(income_statement, indent=4))

    # --------------------------------------------------
    # Balance Sheet
    # --------------------------------------------------

    print("\nFetching Balance Sheet...")

    balance_sheet = provider.get_balance_sheet(
        isin=isin,
        statement_type="consolidated"
    )

    print(json.dumps(balance_sheet, indent=4))

    # --------------------------------------------------
    # Cash Flow
    # --------------------------------------------------

    print("\nFetching Cash Flow...")

    cash_flow = provider.get_cash_flow(
        isin=isin,
        statement_type="consolidated"
    )

    print(json.dumps(cash_flow, indent=4))


if __name__ == "__main__":
    main()