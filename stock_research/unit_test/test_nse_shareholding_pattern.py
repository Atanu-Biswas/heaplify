import json
import tempfile
import unittest
from pathlib import Path

import yaml
from langchain_core.messages import AIMessage

from stock_research.data_collection.providers.nse.shareholding_pattern import (
    ShareholdingPatternCSVError,
    ShareholdingPatternDataHandler,
)
from stock_research.data_collection.providers.nse.shareholding_pattern.facts import (
    build_facts,
    compute_changes,
    format_count,
    format_shares,
)
from stock_research.data_collection.providers.nse.shareholding_pattern.summarizer import (
    ShareholdingSummarizer,
    misattributed_numbers,
    unsupported_numbers,
)
from stock_research.data_collection.providers.nse.shareholding_pattern.xbrl_parser import (
    PROMOTERS,
    ShareholdingXMLError,
    parse_shareholding_xml,
)

HEADER = '\ufeff"COMPANY","PUBLIC (B)","AS ON DATE","ACTION"\n'
ROW = '"Mahindra & Mahindra Limited","78.16","30-SEP-2026","https://e.test/1.xml"\n'


class MockResponse:
    def __init__(self, text):
        self.content = text.encode("utf-8")

    def raise_for_status(self):
        pass


class MockSession:
    def __init__(self, text):
        self.headers = {}
        self.text = text
        self.urls = []

    def get(self, url, timeout):
        self.urls.append(url)
        return MockResponse(self.text)


class ShareholdingPatternDataHandlerTests(unittest.TestCase):
    def _download(self, text, symbol="M&M"):
        with tempfile.TemporaryDirectory() as temp_dir:
            session = MockSession(text)
            result = ShareholdingPatternDataHandler(
                store=None, output_dir=temp_dir, session=session
            ).download_filings(symbol, "2026-06-19", "2026-12-19")
            self.assertEqual(
                Path(result["csv_path"]).read_text(encoding="utf-8"), text
            )
            return result, session

    def test_download_and_parse(self):
        result, session = self._download(HEADER + ROW)
        self.assertIn("symbol=M%26M", session.urls[0])
        self.assertEqual(Path(result["csv_path"]).name, "M_M_19-06-2026_19-12-2026.csv")
        self.assertEqual(result["row_count"], 1)
        self.assertEqual(result["rows"][0]["COMPANY"], "Mahindra & Mahindra Limited")
        self.assertEqual(result["rows"][0]["ACTION"], "https://e.test/1.xml")

    def test_header_only_csv_means_no_filings(self):
        with self.assertRaisesRegex(ShareholdingPatternCSVError, "No shareholding"):
            self._download(HEADER)

    def test_non_csv_and_empty_responses(self):
        with self.assertRaisesRegex(ShareholdingPatternCSVError, "not a share"):
            self._download("<html><body>Access Denied</body></html>")
        with self.assertRaisesRegex(ShareholdingPatternCSVError, "empty"):
            self._download("")


def make_xml(promoter, funds, retail, custodian=0, pledged=0, old_layout=False):
    """Build a small filing in the layout used since June 2025, or the older one."""
    facts = []

    def add(context, name, value):
        facts.append(f'<{name} contextRef="{context}">{value}</{name}>')

    def category(name, shares, holders=1):
        context = f"{name}I" if old_layout else f"{name}_ContextI"
        add(context, "NumberOfShares", shares)
        add(context, "NumberOfShareholders", holders)
        return context

    def holder(group, name, shares):
        instant, duration = (
            (f"{group}001I", f"{group}001D")
            if old_layout
            else (f"{group}_Context15", f"D_{group}_Context15")
        )
        add(instant, "NumberOfShares", shares)
        add(duration, "NameOfTheShareholder", name)
        return instant

    context = category("ShareholdingOfPromoterAndPromoterGroup", promoter)
    pledge_name = (
        "PledgedOrEncumberedNumberOfShares" if old_layout else "NumberOfSharesEncumbered"
    )
    add(context, pledge_name, pledged)
    add(holder("OthersIndianShareholders", "Parent Ltd", promoter), pledge_name, pledged)
    category("PublicShareholding", funds + retail, 101)
    category("MutualFundsOrUti" if old_layout else "MutualFundsOrUTI", funds)
    holder("MutualFundsOrUTI", "Big Fund", funds)
    category(
        "ResidentIndividualShareholdersHoldingNominalShareCapitalUpToRsTwoLakh",
        retail,
        100,
    )
    if custodian:
        category("CustodianOrDRHolder", custodian)
    category("ShareholdingPattern", promoter + funds + retail + custodian, 102)
    return f"<xbrl>{''.join(facts)}</xbrl>".encode()


class ParserAndFactsTests(unittest.TestCase):
    def test_both_layouts_give_the_same_result(self):
        for old_layout in (False, True):
            with self.subTest(old_layout=old_layout):
                parsed = parse_shareholding_xml(
                    make_xml(600, 100, 300, custodian=250, pledged=60,
                             old_layout=old_layout)
                )
                # Custodian (ADR/GDR) shares are not part of the percentage base.
                self.assertEqual(parsed["categories"][PROMOTERS]["percent"], 60.0)
                self.assertEqual(parsed["promoter_pledged_shares"], 60)
                self.assertEqual(
                    [(h["name"], h["section"], h["percent"]) for h in parsed["holders"]],
                    [("Parent Ltd", "promoter", 60.0), ("Big Fund", "public", 10.0)],
                )

    def test_unusable_xml(self):
        for content in (b"<html>", b"<xbrl></xbrl>"):
            with self.assertRaises(ShareholdingXMLError):
                parse_shareholding_xml(content)

    def test_indian_number_format(self):
        self.assertEqual(format_count(2579099), "25,79,099")
        self.assertEqual(format_count(999), "999")
        self.assertEqual(format_shares(10_000_000_000), "1000.00 crore shares")
        self.assertEqual(format_shares(250_000), "2.50 lakh shares")

    def test_facts_state_changes_and_pledge(self):
        before = parse_shareholding_xml(make_xml(600, 100, 300))
        after = parse_shareholding_xml(make_xml(600, 150, 250, pledged=60))
        facts = build_facts(
            after, before, compute_changes(after, before), "30-JUN-2026"
        )
        self.assertIn("60 shares, 10.00% of promoter holding", facts)
        self.assertIn(
            "Mutual funds: increased by 5.00 percentage points, "
            "from 10.00% to 15.00%; 50 shares more",
            facts,
        )
        self.assertIn("Promoters and promoter group (total): unchanged", facts)
        self.assertIn("Public holder Big Fund: increased by 5.00", facts)

    def test_changed_share_count_is_explained(self):
        before = parse_shareholding_xml(make_xml(600, 100, 300))
        after = parse_shareholding_xml(make_xml(600, 400, 1000))
        facts = build_facts(
            after, before, compute_changes(after, before), "30-JUN-2026"
        )
        self.assertIn("percentages can move without any holder buying or selling", facts)
        self.assertNotIn("shares more", facts)

    def test_no_previous_filing(self):
        parsed = parse_shareholding_xml(make_xml(600, 100, 300))
        self.assertIsNone(compute_changes(parsed, None))
        self.assertIn("NOT AVAILABLE", build_facts(parsed, None, None, None))


class MockLLM:
    def __init__(self, *replies):
        self.replies = replies
        self.calls = []

    def invoke(self, messages):
        self.calls.append(messages)
        index = min(len(self.calls), len(self.replies)) - 1
        return AIMessage(content=self.replies[index])


def reply(count, line="Promoters hold a majority."):
    return json.dumps({"summary_lines": [line] * count, "follow_up": []})


class SummarizerTests(unittest.TestCase):
    def test_numbers_must_match_value_and_unit(self):
        source = "Mutual funds: 5.65% (20.43 crore shares; 25,79,099 holders)"
        self.assertEqual(
            unsupported_numbers("5.65% is 20.43 crore; 2579099 holders, 3 funds", source),
            [],
        )
        self.assertEqual(
            unsupported_numbers("5.6% is 20.43 lakh", source), ["5.6", "20.43 lakh"]
        )

    def test_number_given_to_the_wrong_holder(self):
        names = ["GMR Enterprises Ltd", "GMR Infra LLP", "GVL Investments"]
        source = (
            "Mutual funds: 2.50%\n"
            "Promoter GVL Investments: increased by 4.23 percentage points\n"
            "GMR Infra LLP: 11.54%; 93.50% of this holding is pledged\n"
            "GMR Enterprises Ltd: 2.50%"
        )
        self.assertEqual(
            misattributed_numbers(
                [
                    "GVL Investments rose by 4.23 percentage points.",
                    "GMR Infra has pledged 93.50% of its 11.54%.",
                    "Mutual funds hold 2.50%.",
                ],
                source,
                names,
            ),
            [],
        )
        self.assertEqual(
            misattributed_numbers(
                ["GMR Enterprises rose by 4.23 points.", "Promoter pledge is 93.50%."],
                source,
                names,
            ),
            [
                "4.23 belongs to GVL Investments",
                "93.50 belongs to GMR Infra LLP",
            ],
        )

    def test_retries_until_valid(self):
        llm = MockLLM("not json", reply(5), reply(12, "Holding is 99.99%."), reply(15))
        result = ShareholdingSummarizer(llm).summarize({}, "Promoters: 60.00%")
        # Three attempts: the last one has the right length but a wrong number.
        self.assertEqual(len(llm.calls), 3)
        self.assertEqual(result["status"], "needs_review")

        llm = MockLLM(reply(5), reply(15))
        result = ShareholdingSummarizer(llm).summarize({}, "Promoters: 60.00%")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["summary_line_count"], 15)


class UrlSession:
    def __init__(self, pages):
        self.headers = {}
        self.pages = pages

    def get(self, url, timeout):
        for part, content in self.pages.items():
            if part in url:
                response = MockResponse("")
                response.content = content
                return response
        raise AssertionError(f"Unexpected URL {url}")


class HandleTests(unittest.TestCase):
    def test_rows_are_compared_with_the_filing_before_them(self):
        header = (
            "COMPANY,PROMOTER & PROMOTER GROUP (A),AS ON DATE,ACTION\n"
        )
        session = UrlSession({
            "from_date=19-06-2026": (
                header
                + "X,60,30-SEP-2026,https://e.test/sep.xml\n"
                + "X,55,30-JUN-2026,https://e.test/jun.xml\n"
                + "X,60,31-MAY-2026,https://e.test/broken.xml\n"
            ).encode(),
            "to_date=18-06-2026": (
                header + "X,50,31-MAR-2026,https://e.test/mar.xml\n"
            ).encode(),
            "sep.xml": make_xml(600, 100, 300),
            "jun.xml": make_xml(600, 100, 300),
            "broken.xml": b"<html>",
            "mar.xml": make_xml(500, 200, 300),
        })
        with tempfile.TemporaryDirectory() as temp_dir:
            result = ShareholdingPatternDataHandler(
                store=None, output_dir=temp_dir, session=session, llm_instance=MockLLM(reply(15))
            ).handle("X", "2026-06-19", "2026-12-19")
            dumped = json.loads(Path(result["json_path"]).read_text(encoding="utf-8"))
            self.assertEqual(
                dumped, yaml.safe_load(Path(result["yaml_path"]).read_text("utf-8"))
            )
        sep, jun, broken = result["rows"]
        self.assertEqual(sep["compared_with"], "30-JUN-2026")
        self.assertEqual(sep["llm_summary"]["status"], "completed")
        self.assertEqual(sep["warnings"], [])
        # The CSV says 55% but the XML says 60%; the previous filing is unreadable.
        self.assertEqual(len(jun["warnings"]), 2)
        self.assertIsNone(jun["compared_with"])
        self.assertEqual(broken["llm_summary"]["status"], "error")


if __name__ == "__main__":
    unittest.main()
