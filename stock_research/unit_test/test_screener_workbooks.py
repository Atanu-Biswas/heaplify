"""Search of NSE shares, and Screener files uploaded by the user, in the database and the API."""

import io
import unittest
import uuid
from unittest.mock import patch

import psycopg
from fastapi.testclient import TestClient
from openpyxl import Workbook

from stock_research import api
from stock_research.agents.util.data_provider import FinancialMetricDataProvider
from stock_research.config.settings import settings
from stock_research.data_collection.providers.screener import (
    Stock,
    UnknownSymbolError,
    WorkbookError,
    check,
    find_stock,
    normalize_symbol,
    search,
    symbols,
    workbooks,
)
from stock_research.data_collection.providers.screener.workbooks import read_workbook, same_company
from stock_research.database.workbook_store import WorkbookStore
from stock_research.unit_test.example_workbook import EXAMPLE, MemoryWorkbooks, example_workbook

SHARES = {stock.symbol: stock for stock in (
    Stock("RELIANCE", "INE002A01018", "RELIANCE INDUSTRIES LTD"),
    Stock("RPOWER", "INE614G01033", "RELIANCE POWER LTD."),
    Stock("TCS", "INE467B01029", "TATA CONSULTANCY SERV LT"),
    Stock("TATACONSUM", "INE192A01025", "TATA CONSUMER PRODUCT LTD"),
    Stock("TMPV", "INE155A01022", "TATA MOTORS PASS VEH LTD"),
    Stock("M&M", "INE101A01026", "MAHINDRA & MAHINDRA LTD"),
    Stock("INFY", "INE009A01021", "INFOSYS LIMITED"),
)}


def excel(name, sales=100):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Data Sheet"
    sheet.append(["COMPANY NAME", name])
    sheet.append(["Sales", sales])
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


class SearchAndCheckTest(unittest.TestCase):
    def setUp(self):
        change = patch.object(symbols, "_load", lambda: SHARES)
        change.start()
        self.addCleanup(change.stop)

    def test_search_finds_names_and_symbols_but_never_guesses(self):
        def found(query):
            return [stock.symbol for stock in search(query)]

        self.assertEqual(found("reliance"), ["RELIANCE", "RPOWER"])
        self.assertEqual(found("tcs"), ["TCS"])
        self.assertEqual(found("tata cons"), ["TCS", "TATACONSUM"])
        self.assertEqual(found("m&m"), ["M&M"])
        self.assertEqual(found("infosys"), ["INFY"])
        self.assertEqual(found("zomato"), [])
        self.assertEqual(find_stock("tcs.ns").name, "TATA CONSULTANCY SERV LT")
        with self.assertRaisesRegex(UnknownSymbolError, "Did you mean: INFY"):
            find_stock("INFOSYS")
        for text in (" tcs ", "TCS.NS", "nse:TCS"):
            self.assertEqual(normalize_symbol(text), "TCS")

    def test_company_names_of_both_lists_are_matched(self):
        self.assertTrue(same_company("TATA CONSULTANCY SERVICES LTD", "TATA CONSULTANCY SERV LT"))
        self.assertTrue(same_company("INFOSYS LTD", "INFOSYS LIMITED"))
        self.assertTrue(same_company("TRANSFORMERS & RECTIFIERS (INDIA) LTD", "TRANS & RECTI. LTD"))
        self.assertFalse(same_company("TATA MOTORS LTD", "TATA CONSULTANCY SERV LT"))
        self.assertFalse(same_company("RELIANCE POWER LTD", "RELIANCE INDUSTRIES LTD"))
        self.assertFalse(same_company("LTD", "LIMITED"))

    def test_wrong_or_broken_files_are_refused(self):
        cases = {
            "not of Reliance Industries": excel("RELIANCE POWER LTD"),
            "no sales figures": excel("RELIANCE INDUSTRIES LTD", sales=None),
            "not an Excel file": b"PK broken",
            "larger than": b"x" * (workbooks.MAX_FILE_BYTES + 1),
        }
        for message, content in cases.items():
            with self.assertRaisesRegex(WorkbookError, message):
                check(SHARES["RELIANCE"], content)
        workbook = Workbook()
        workbook.active.title = "Other"
        output = io.BytesIO()
        workbook.save(output)
        with self.assertRaisesRegex(WorkbookError, "no 'Data Sheet'"):
            read_workbook(output.getvalue())
        self.assertEqual(check(EXAMPLE, example_workbook()),
                         {"company": "EXAMPLE INDUSTRIES LTD", "latest_year": 2026})

    def test_api_for_the_app(self):
        store = MemoryWorkbooks()
        with patch.object(api, "default_workbook_store", lambda: store):
            client = TestClient(api.app)
            self.assertEqual(client.get("/").headers["content-type"], "text/html; charset=utf-8")
            self.assertEqual(
                [s["symbol"] for s in client.get("/stocks", params={"q": "tata"}).json()],
                ["TATACONSUM", "TCS", "TMPV"],
            )
            stock = client.get("/stocks/M%26M").json()
            self.assertEqual(stock["screener_page"],
                             "https://www.screener.in/company/M%26M/consolidated/")
            self.assertIsNone(stock["workbook"])
            self.assertEqual(client.get("/stocks/INFOSYS").status_code, 404)
            wrong = client.put("/stocks/M%26M/workbook", content=excel("TATA MOTORS LTD"))
            self.assertEqual(wrong.status_code, 422)
            self.assertIn("not of Mahindra", wrong.json()["detail"])
            added = client.put("/stocks/M%26M/workbook",
                               content=example_workbook("MAHINDRA & MAHINDRA LTD"))
            self.assertEqual(added.json()["workbook"]["latest_year"], 2026)
            self.assertEqual(client.put("/stocks/TCS/workbook", content=b"").status_code, 422)
            self.assertEqual(set(client.get("/setup").json()),
                             {"openrouter", "upstox", "langfuse", "governance_refresh"})


class WorkbookStoreTest(unittest.TestCase):
    """The files in PostgreSQL, in a temporary schema."""

    def setUp(self):
        if not settings.DATABASE_URL:
            self.skipTest("DATABASE_URL is not configured")
        schema = f"test_{uuid.uuid4().hex}"
        try:
            self._execute(f"CREATE SCHEMA {schema}")
        except psycopg.OperationalError as exc:
            self.skipTest(f"Database is not reachable: {exc}")
        self.addCleanup(self._execute, f"DROP SCHEMA {schema} CASCADE")
        self.store = WorkbookStore(psycopg.conninfo.make_conninfo(
            settings.DATABASE_URL, options=f"-c search_path={schema}"
        ))
        self.store.create_tables()

    @staticmethod
    def _execute(statement):
        with psycopg.connect(settings.DATABASE_URL, connect_timeout=5) as connection:
            connection.execute(statement)

    def test_an_uploaded_file_is_found_by_the_agents(self):
        tcs = SHARES["TCS"]
        self.assertIsNone(self.store.status("TCS"))
        added = self.store.add(tcs, example_workbook("TATA CONSULTANCY SERVICES LTD"))
        self.assertEqual(added["latest_year"], 2026)
        self.assertEqual(self.store.status("TCS")["company"], "TATA CONSULTANCY SERVICES LTD")
        self.assertEqual(self.store.find(symbol="tcs"), tcs.isin)
        provider = FinancialMetricDataProvider(self.store, upstox_provider=None)
        self.assertEqual(provider.find_workbook("TCS"), tcs.isin)
        collected = provider.collect(isin=tcs.isin)
        self.assertEqual(collected["company"]["name"], "TATA CONSULTANCY SERVICES LTD")

        # A new file replaces the old one, also under a new symbol of the company.
        self.store.add(Stock("TCSNEW", tcs.isin, tcs.name), excel("TATA CONSULTANCY SERVICES"))
        self.assertIsNone(self.store.status("TCS"))
        self.assertIsNone(self.store.status("TCSNEW")["latest_year"])

    def test_never_the_file_of_another_company(self):
        self.store.add(SHARES["RELIANCE"], example_workbook("RELIANCE INDUSTRIES LTD"))
        with self.assertRaises(WorkbookError):
            self.store.add(SHARES["RPOWER"], example_workbook("RELIANCE INDUSTRIES LTD"))
        for isin, symbol in ((None, "RPOWER"), (None, "RELIANCE INDUSTRIES"), ("INE614G01033", None),
                             (None, None), ("INE614G01033", "RELIANCE")):
            with self.subTest(symbol or isin), self.assertRaises(FileNotFoundError):
                self.store.find(isin=isin, symbol=symbol)
        with self.assertRaises(FileNotFoundError):
            self.store.content("INE614G01033")


if __name__ == "__main__":
    unittest.main()
