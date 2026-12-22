"""A Screener export of a made-up company, and a store of uploaded files that needs no database.

The layout is that of the "Data Sheet" of a real export; every figure is invented.
"""

from __future__ import annotations

import io
from datetime import date, datetime
from typing import Any

from openpyxl import Workbook

from stock_research.data_collection.providers.screener import Stock, check

EXAMPLE = Stock("EXAMPLE", "INE000E01010", "EXAMPLE INDUSTRIES LTD")

YEARS = range(2017, 2027)
QUARTERS = [
    datetime(2024, 6, 30), datetime(2024, 9, 30), datetime(2024, 12, 31), datetime(2025, 3, 31),
    datetime(2025, 6, 30), datetime(2025, 9, 30), datetime(2025, 12, 31), datetime(2026, 3, 31),
    datetime(2026, 6, 30), datetime(2026, 9, 30),
]


def _profit_and_loss(sales: float) -> dict[str, float]:
    costs = {
        "Raw Material Cost": 0.55, "Change in Inventory": 0.01, "Power and Fuel": 0.03,
        "Other Mfr. Exp": 0.03, "Employee Cost": 0.05, "Selling and admin": 0.04,
        "Other Expenses": 0.01, "Other Income": 0.02, "Depreciation": 0.04, "Interest": 0.02,
    }
    rows = {"Sales": sales, **{name: round(sales * share, 1) for name, share in costs.items()}}
    expenses = sum(rows[name] for name in costs if name not in (
        "Change in Inventory", "Other Income", "Depreciation", "Interest"))
    before_tax = (sales - expenses + rows["Change in Inventory"] + rows["Other Income"]
                  - rows["Depreciation"] - rows["Interest"])
    tax = round(before_tax * 0.25, 1)
    return {**rows, "Profit before tax": round(before_tax, 1), "Tax": tax,
            "Net profit": round(before_tax - tax, 1),
            "Dividend Amount": round((before_tax - tax) * 0.2, 1)}


def example_workbook(company: str = EXAMPLE.name) -> bytes:
    """The export as bytes, with ten years and ten quarters of figures."""
    sheet: dict[int, list[Any]] = {
        1: ["COMPANY NAME", company], 2: ["LATEST VERSION", 2.1], 3: ["CURRENT VERSION", 2.1],
        5: ["META"], 6: ["Number of shares"], 7: ["Face Value", 10.0],
        8: ["Current Price", 520.0], 9: ["Market Capitalization", 52000.0],
        15: ["PROFIT & LOSS"], 16: ["Report Date", *(datetime(year, 3, 31) for year in YEARS)],
        40: ["Quarters"], 41: ["Report Date", *QUARTERS],
        55: ["BALANCE SHEET"], 56: ["Report Date", *(datetime(year, 3, 31) for year in YEARS)],
        80: ["CASH FLOW:"], 81: ["Report Date", *(datetime(year, 3, 31) for year in YEARS)],
        92: ["DERIVED:"],
    }
    annual = [_profit_and_loss(round(1000 * 1.1 ** index, 1)) for index, _ in enumerate(YEARS)]
    for row, name in enumerate(annual[0], start=17):
        sheet[row] = [name, *(year[name] for year in annual)]

    quarterly = []
    for index, _ in enumerate(QUARTERS):
        sales = round(330 * 1.024 ** index, 1)
        expenses = round(sales * 0.7, 1)
        before_tax = round(sales - expenses + sales * 0.02 - sales * 0.06, 1)
        quarterly.append({
            "Sales": sales, "Expenses": expenses, "Other Income": round(sales * 0.02, 1),
            "Depreciation": round(sales * 0.04, 1), "Interest": round(sales * 0.02, 1),
            "Profit before tax": before_tax, "Tax": round(before_tax * 0.25, 1),
            "Net profit": round(before_tax * 0.75, 1), "Operating Profit": round(sales - expenses, 1),
        })
    for row, name in enumerate(quarterly[0], start=42):
        sheet[row] = [name, *(quarter[name] for quarter in quarterly)]

    balance = []
    for index, year in enumerate(annual):
        reserves = round(600 + sum(item["Net profit"] - item["Dividend Amount"]
                                   for item in annual[:index + 1]), 1)
        borrowings = round(400 - 20 * index, 1)
        other_liabilities = round(250 + 15 * index, 1)
        total = round(100 + reserves + borrowings + other_liabilities, 1)
        net_block, work, investments = round(total * 0.5, 1), round(total * 0.05, 1), round(total * 0.15, 1)
        balance.append({
            "Equity Share Capital": 100.0, "Reserves": reserves, "Borrowings": borrowings,
            "Other Liabilities": other_liabilities, "Total": total, "Net Block": net_block,
            "Capital Work in Progress": work, "Investments": investments,
            "Other Assets": round(total - net_block - work - investments, 1), "Total ": total,
            "Receivables": round(year["Sales"] * 0.1, 1), "Inventory": round(year["Sales"] * 0.12, 1),
            "Cash & Bank": round(50 + 10 * index, 1), "No. of Equity Shares": 100_000_000.0,
            "Face value": 10.0,
        })
    for row, name in enumerate(balance[0], start=57):
        sheet[row] = [name.strip(), *(year[name] for year in balance)]

    cash = []
    for year in annual:
        operating = round(year["Net profit"] + year["Depreciation"], 1)
        investing = round(-year["Sales"] * 0.06, 1)
        financing = round(-year["Dividend Amount"] - 20, 1)
        cash.append({"Cash from Operating Activity": operating,
                     "Cash from Investing Activity": investing,
                     "Cash from Financing Activity": financing,
                     "Net Cash Flow": round(operating + investing + financing, 1)})
    for row, name in enumerate(cash[0], start=82):
        sheet[row] = [name, *(year[name] for year in cash)]
    sheet[90] = ["PRICE:", *(round(180 * 1.12 ** index, 2) for index, _ in enumerate(YEARS))]
    sheet[93] = ["Adjusted Equity Shares in Cr", *(10.0 for _ in YEARS)]

    workbook = Workbook()
    data = workbook.active
    data.title = "Data Sheet"
    for row, values in sheet.items():
        for column, value in enumerate(values, start=1):
            data.cell(row, column, value)
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


class MemoryWorkbooks:
    """The methods of WorkbookStore, in memory."""

    def __init__(self, *stocks: Stock) -> None:
        self.files: dict[str, dict[str, Any]] = {}
        for stock in stocks:
            self.add(stock, example_workbook(stock.name))

    def add(self, stock: Stock, content: bytes) -> dict[str, Any]:
        found = {**check(stock, content), "added": date.today().isoformat()}
        self.files = {isin: item for isin, item in self.files.items()
                      if item["symbol"] != stock.symbol}
        self.files[stock.isin] = {**found, "symbol": stock.symbol, "content": content}
        return found

    def status(self, symbol: str) -> dict[str, Any] | None:
        item = next((item for item in self.files.values() if item["symbol"] == symbol), None)
        return item and {key: item[key] for key in ("company", "latest_year", "added")}

    def find(self, isin: str | None = None, symbol: str | None = None) -> str:
        for found, item in self.files.items():
            if (found == str(isin).upper()) if isin else (item["symbol"] == str(symbol).upper()):
                return found
        raise FileNotFoundError(f"There is no Screener file for {isin or symbol}")

    def content(self, isin: str) -> bytes:
        if isin not in self.files:
            raise FileNotFoundError(f"There is no Screener file for {isin}")
        return self.files[isin]["content"]


def skip_without_upload(test: Any, isin: str) -> None:
    """Skip a test with real data if that stock has no uploaded Screener file."""
    import psycopg

    from stock_research.database.workbook_store import default_workbook_store

    try:
        default_workbook_store().find(isin=isin)
    except (FileNotFoundError, RuntimeError, psycopg.Error):
        test.skipTest(f"No uploaded Screener file for {isin}")
