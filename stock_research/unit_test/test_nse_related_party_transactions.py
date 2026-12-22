import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import requests
from langchain_core.messages import AIMessage

from stock_research.data_collection.errors import NoFilingsError
from stock_research.data_collection.providers.nse.related_party_transactions import (
    RelatedPartyCSVError,
    RelatedPartyTransactionsDataHandler,
)
from stock_research.data_collection.providers.nse.related_party_transactions.facts import (
    ASSOCIATES,
    FUNDS,
    GROUP,
    OTHERS,
    PEOPLE,
    SUBSIDIARIES,
    build_facts,
    half_year_revenue,
    relationship_group,
)
from stock_research.data_collection.providers.nse.related_party_transactions.summarizer import (
    RelatedPartySummarizer,
    inverted_roles,
    unsupported_claims,
    wrong_parties,
    wrong_side,
)
from stock_research.data_collection.providers.nse.related_party_transactions.xbrl_parser import (
    RelatedPartyFileError,
    parse_related_party_page,
    parse_related_party_xml,
)
from stock_research.data_collection.source_registry import SOURCE_HANDLERS

CRORE = 10_000_000
END = date(2026, 9, 30)
NOT_FOUND_PAGE = b"<!DOCTYPE html>\n<html><body>File does not exist</body></html>"
XML_NAMES = {
    "entity": "NameOfListedEntityOrSubsidiaryEnteringIntoTheTransaction",
    "counterparty": "NameOfCounterParty",
    "relationship": "RelationshipOfTheCounterpartyWithTheListedEntityOrItsSubsidiary",
    "type": "TypeOfRelatedPartyTransaction",
    "detail": "DetailsOfOtherRelatedPartyTransaction",
    "approved": "ValueOfTheRelatedPartyTransactionAsApprovedByTheAuditCommittee",
    "amount": "AmountOfRelatedPartyTransactionDuringTheReportingPeriod",
}


def deal(party="X Limited", kind="Sale of goods or services", amount=0.0, **other):
    """Amounts are in crore."""
    row = {"entity": "ABC Limited", "counterparty": party, "relationship": "Subsidiary",
           "type": kind, "amount": amount, **other}
    return {
        key: value * CRORE if isinstance(value, (int, float)) else value
        for key, value in row.items()
    }


def parsed(*rows, revenue=1000):
    return {
        "entered_into_transactions": "true", "company": "ABC Limited", "policy_updated": None,
        "revenue": [{"name": "RevenueFromOperations", "start": "2026-04-01",
                     "end": "2026-09-30", "amount": revenue * CRORE}],
        "transactions": list(rows),
    }


def facts_for(*rows, year_ago=None):
    return build_facts(parsed(*rows), "ABC Limited", END, 1000 * CRORE, year_ago)


def make_xml(rows, with_section=True):
    text = [
        '<x:xbrl xmlns:x="x" xmlns:d="d" xmlns:c="c">'
        '<x:context id="Half"><x:period><x:startDate>2026-04-01</x:startDate>'
        "<x:endDate>2026-09-30</x:endDate></x:period></x:context>"
        f'<c:RevenueFromOperations contextRef="Half">{1000 * CRORE}</c:RevenueFromOperations>'
    ]
    if with_section:
        text.append(
            "<c:WhetherTheCompanyHasEnteredIntoAnyRelatedPartyTransactionDuringThePeriod "
            f'contextRef="Half">{"true" if rows else "false"}'
            "</c:WhetherTheCompanyHasEnteredIntoAnyRelatedPartyTransactionDuringThePeriod>"
        )
    for number, row in enumerate(rows):
        for kind, period in (
            ("D", "<x:startDate>2026-07-01</x:startDate><x:endDate>2026-09-30</x:endDate>"),
            ("O", "<x:instant>2026-06-30</x:instant>"),
            ("C", "<x:instant>2026-09-30</x:instant>"),
        ):
            text.append(
                f'<x:context id="{kind}{number}"><x:period>{period}</x:period><x:scenario>'
                '<d:explicitMember dimension="c:RelatedPartyTransactionAxis">'
                f"c:RelatedPartyTransactionDomain{number}</d:explicitMember>"
                "</x:scenario></x:context>"
            )
        for field, name in XML_NAMES.items():
            if field in row:
                text.append(f'<c:{name} contextRef="D{number}">{row[field]}</c:{name}>')
        for kind, field in (("O", "opening"), ("C", "closing")):
            if field in row:
                text.append(
                    f'<c:AmountOfRelatedPartyTransaction contextRef="{kind}{number}">'
                    f"{row[field]}</c:AmountOfRelatedPartyTransaction>"
                )
    return "".join([*text, "</x:xbrl>"]).encode()


def make_page(rows, old_layout=False):
    """The web page in lakhs, the way NSE shows it."""
    def shown(value):
        lakhs = f"{abs(value or 0) / 100_000:,.2f}"
        return f"({lakhs})" if (value or 0) < 0 else lakhs

    def tr(cells):
        return "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"

    text = [
        "<html><h3>Amount in (Lakhs)</h3><table>",
        tr(["A", "Date of start of reporting period", "01-07-2026", "01-04-2026"]),
        tr(["B", "Date of end of reporting period", "30-09-2026", "30-09-2026"]),
        tr(["", "Revenue from operations", "50,000.00", "1,00,000.00"]),
        "</table><h3>Amount in (Lakhs)</h3><table>",
        "<tr><td>Format for Disclosure of Related Party Transactions</td></tr>",
    ]
    for number, row in enumerate(rows, 1):
        text.append(tr([
            number, row["entity"], "", row["counterparty"].replace("&", "&amp;"), "",
            row["relationship"], row["type"], row.get("detail", ""),
            shown(row.get("approved")), "Approved", *([] if old_layout else ["", ""]),
            shown(row["amount"]), shown(row.get("opening")), shown(row.get("closing")),
            "", "", "", "", "Loan", "900.0", "5 years", "Unsecured", "Business", "",
        ]))
    return "".join([*text, "</table></html>"]).encode()


class FakeSession:
    def __init__(self, pages):
        self.headers, self.pages, self.urls = {}, pages, []

    def get(self, url, timeout=None):
        self.urls.append(url)
        content = next((c for part, c in self.pages.items() if part in url), None)
        response = MagicMock()
        if content is None:
            error = requests.HTTPError("404 Not Found", response=MagicMock(status_code=404))
            response.raise_for_status.side_effect = error
        elif isinstance(content, Exception):
            raise content
        else:
            response.content = content
        return response


class FakeLLM:
    def __init__(self, *lines):
        self.lines, self.calls = list(lines), []

    def invoke(self, messages):
        self.calls.append(messages)
        return AIMessage(content=json.dumps({"summary_lines": self.lines, "follow_up": []}))


class ParserTest(unittest.TestCase):
    def test_transactions_and_balances_from_xml(self):
        row = deal("X & Y Limited".replace("&", "and"), amount=5, opening=1, closing=-2)
        result = parse_related_party_xml(make_xml([row]))
        self.assertEqual(result["transactions"], [row])
        self.assertEqual(result["entered_into_transactions"], "true")
        self.assertEqual(result["revenue"][0]["amount"], 1000 * CRORE)

    def test_error_page_is_not_a_filing(self):
        for parse in (parse_related_party_xml, parse_related_party_page):
            with self.assertRaises(RelatedPartyFileError):
                parse(NOT_FOUND_PAGE)

    def test_web_page_gives_the_same_values_in_both_layouts(self):
        row = deal("X & Y Limited", amount=-5, opening=1, closing=2, approved=3)
        for old_layout in (False, True):
            result = parse_related_party_page(make_page([row], old_layout))
            (read,) = result["transactions"]
            self.assertEqual({key: read[key] for key in row}, row)
            self.assertEqual(
                (read["interest_rate"], read["tenure"], read["security"], read["purpose"]),
                ("9", "5 years", "Unsecured", "Business"),
            )
            self.assertEqual(half_year_revenue(result, END, None), 1000 * CRORE)

    def test_web_page_with_unknown_columns_is_rejected(self):
        page = make_page([deal(amount=1)]).replace(b"<td>Business</td>", b"")
        with self.assertRaises(RelatedPartyFileError):
            parse_related_party_page(page)


class FactsTest(unittest.TestCase):
    def test_relationship_groups(self):
        for text, group in {
            "Wholly-Owned Subsidiary": SUBSIDIARIES,
            "Subsidiaries of Ultimate Holding Company": GROUP,
            "Associates of Holding Company and their subsidiaries": GROUP,
            "Entity under Common Control": GROUP,
            "Joint Venture": ASSOCIATES,
            "Entities where KMP have significant influence": PEOPLE,
            "Employee funds": FUNDS,
            "Related party of Subsidiaries": OTHERS,
        }.items():
            self.assertEqual(relationship_group(text), group, text)

    def test_totals_use_only_the_company_itself(self):
        text, _, must_mention, _ = facts_for(
            deal(amount=100), deal("Y Limited", amount=50),
            {**deal("Z Limited", amount=700), "entity": "X Limited"},
        )
        self.assertIn(
            "- Sale of goods or services: Rs. 150.00 crore, equal to 15.00% of the "
            "company's revenue", text,
        )
        self.assertIn(
            "- Sale of goods or services to Z Limited by X Limited: Rs. 700.00 crore", text
        )
        self.assertIn("NOT AVAILABLE: comparison", text)
        self.assertIn(["Rs. 150.00 crore"], [point["any_of"] for point in must_mention])

    def test_comparison_with_a_year_earlier(self):
        text, *_ = facts_for(
            deal(amount=150), year_ago=parsed(deal("X LTD".replace("LTD", "Ltd."), amount=100))
        )
        self.assertIn(
            "- Sale of goods or services to X Limited: Rs. 150.00 crore (previous year: "
            "Rs. 100.00 crore; increased by 50.00%)", text,
        )

    def test_loans_hidden_under_other_transactions_and_repeated_balances(self):
        loan = deal(
            "X Limited", "Any other transaction", 10, detail="Loans and advances given",
            closing=40,
        )
        text, _, must_mention, _ = facts_for(loan, {**loan, "amount": 5 * CRORE})
        self.assertIn(
            "Outstanding loans, deposits and advances: Rs. 40.00 crore at the end", text
        )
        self.assertTrue(any("outstanding loans" in point["topic"] for point in must_mention))

    def test_interest_rate_as_fraction_and_as_percentage(self):
        for rate in ("0.094", "9.4"):
            text, *_ = facts_for(deal(
                "X Limited", "Loan", 10, closing=10, interest_rate=rate, funds_nature="Loan"
            ))
            self.assertIn("Loan (given), with X Limited", text)
            self.assertIn("9.40% interest", text)

    def test_guarantees_given_and_taken_are_not_added_up(self):
        text, *_ = facts_for(
            deal(kind="Any other transaction", detail="Guarantees given", closing=30),
            deal(kind="Any other transaction", detail="Guarantees taken", closing=20),
        )
        self.assertIn("- Guarantees given, total: Rs. 30.00 crore", text)
        self.assertIn("- Guarantees taken, total: Rs. 20.00 crore", text)

    def test_deal_above_its_approved_amount_must_be_mentioned(self):
        text, _, must_mention, _ = facts_for(deal(amount=15, approved=10))
        self.assertIn("ABOVE THE APPROVED AMOUNT", text)
        self.assertIn("against Rs. 10.00 crore approved", text)
        self.assertTrue(any("above its approved" in point["topic"] for point in must_mention))
        self.assertIn("none found", facts_for(deal(amount=5, approved=10))[0])

    def test_large_rights_issue_money_must_be_mentioned(self):
        _, _, must_mention, _ = facts_for(
            deal(amount=200),
            deal(kind="Any other transaction", detail="Share application money", amount=90),
        )
        self.assertTrue(any("application money" in p["topic"] for p in must_mention))

    def test_year_end_revenue_is_the_sum_of_two_quarters(self):
        def quarter(start, end, amount, name="Income"):
            return {"revenue": [{"name": name, "start": start, "end": end, "amount": amount}]}
        last = quarter("2026-01-01", "2026-03-31", 7)
        before = quarter("2025-10-01", "2025-12-31", 5)
        self.assertEqual(half_year_revenue(last, date(2026, 3, 31), before), 12)
        self.assertIsNone(half_year_revenue(last, date(2026, 3, 31), None))


class ChecksTest(unittest.TestCase):
    SOURCE = (
        "- Sale of goods or services to X Private Limited: Rs. 12.00 crore\n"
        "- Purchase of goods or services from Y Limited: Rs. 34.00 crore\n"
        "- Buying and selling together, with own subsidiaries: Rs. 46.00 crore\n"
        "- Sale of goods or services to Z Limited by Sub Limited: Rs. 56.00 crore"
    )
    PARTIES = ["X Private Limited", "Y Limited", "Z Limited"]

    def test_amount_of_another_party(self):
        check = lambda line: wrong_parties([line], self.SOURCE, self.PARTIES)
        self.assertEqual(check("The company sold goods of Rs. 12.00 crore to X Pvt Ltd."), [])
        self.assertTrue(check("The company sold goods of Rs. 12.00 crore to Y Limited."))

    def test_side_of_the_deal(self):
        check = lambda line: wrong_side([line], self.SOURCE)
        self.assertEqual(check("Sub Limited sold goods of Rs. 56.00 crore to Z Limited."), [])
        self.assertTrue(check("The company sold goods of Rs. 56.00 crore to Z Limited."))
        self.assertTrue(check("Sales to subsidiaries were Rs. 46.00 crore."))
        self.assertTrue(check("Sales to Y Limited were Rs. 34.00 crore."))

    def test_other_party_as_the_actor(self):
        self.assertTrue(inverted_roles(["X Private Limited had sales of Rs. 12 crore."],
                                       self.PARTIES))
        self.assertEqual(inverted_roles(["The company sold goods to X Private Limited."],
                                        self.PARTIES), [])

    def test_claims_the_figures_do_not_show(self):
        for line in ("Seventy-six of 173 deals had no approval.",
                     "No deal was above its limit, ensuring compliance with policy.",
                     "Deals with promoters need attention."):
            self.assertTrue(unsupported_claims([line], self.SOURCE), line)
        self.assertEqual(
            unsupported_claims(["No deal was above its approved amount."], self.SOURCE), []
        )


HEADER = (
    '\ufeff"SYMBOL \n","COMPANY NAME \n","QUARTER END DATE \n","TYPE OF SUBMISSION \n",'
    '"CONSOLIDATED / STANDALONE \n","DETAILS \n","XBRL \n","REVISED DATE/TIME \n",'
    '"EXCHANGE DISSEMINATION TIME \n"\n'
)
HOST = "https://nsearchives.nseindia.in/corporate/"


def csv_row(quarter, scope, name, submitted):
    return (
        f'"ABC","ABC Limited","{quarter}","Original","{scope}","{HOST}{name}.html",'
        f'"{HOST}{name}.xml",,"{submitted}"\n'
    )


class HandlerTest(unittest.TestCase):
    LINE = "The company sold goods and services of Rs. 100.00 crore to X Limited."

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name

    def run_handler(self, rows, files, earlier=""):
        self.llm = FakeLLM(*[self.LINE] * 3)
        self.session = FakeSession({
            # The second CSV is the one for the time before the date range.
            "from_date=01-10-2026": (HEADER + "".join(rows)).encode(),
            "integrated-filing-results": (HEADER + earlier).encode(),
            **files,
        })
        return RelatedPartyTransactionsDataHandler(
            output_dir=self.directory, session=self.session, llm_instance=self.llm, store=None
        ).handle("abc", "2026-10-01", "2026-12-19")

    SEPTEMBER = csv_row("30-SEP-2026", "Standalone", "sep", "30-Oct-2026 21:32:05")

    def test_only_half_years_with_the_table_are_summarized(self):
        result = self.run_handler(
            [
                csv_row("31-DEC-2026", "Standalone", "dec", "15-Dec-2026 10:00:00"),
                self.SEPTEMBER,
                csv_row("30-SEP-2026", "Consolidated", "cons", "30-Oct-2026 21:32:55"),
            ],
            {"dec.xml": make_xml([], with_section=False), "sep.xml": make_xml([deal(amount=100)])},
        )
        self.assertEqual([row["quarter_end"] for row in result["rows"]], ["2026-09-30"])
        self.assertFalse(any("cons" in url for url in self.session.urls))
        (row,) = result["rows"]
        self.assertEqual(len(row["transactions"]), 1)
        self.assertFalse(row["incomplete"])
        self.assertIn("REQUIRED POINTS", self.llm.calls[0][1].content)
        self.assertTrue(Path(result["json_path"]).exists())
        self.assertNotIn("transactions:", Path(result["yaml_path"]).read_text())

    def test_latest_submission_is_used(self):
        result = self.run_handler(
            [self.SEPTEMBER,
             csv_row("30-SEP-2026", "Standalone", "revised", "10-Nov-2026 10:00:00")],
            {"sep.xml": make_xml([deal(amount=1)]), "revised.xml": make_xml([deal(amount=100)])},
        )
        (row,) = result["rows"]
        self.assertTrue(row["file"]["url"].endswith("revised.xml"))

    def test_web_page_replaces_a_missing_xml(self):
        result = self.run_handler([self.SEPTEMBER], {"sep.html": make_page([deal(amount=100)])})
        (row,) = result["rows"]
        self.assertTrue(row["file"]["url"].endswith("sep.html"))
        self.assertIn("Rs. 100.00 crore", row["facts"])

    def test_unreadable_filing_is_an_error_and_not_skipped(self):
        result = self.run_handler([self.SEPTEMBER], {})
        self.assertEqual(result["rows"][0]["llm_summary"]["status"], "error")
        self.assertEqual(self.llm.calls, [])

    def test_only_temporary_failures_are_tried_again(self):
        earlier = csv_row("30-SEP-2025", "Standalone", "old", "30-Oct-2025 21:00:00")
        files = {"sep.xml": make_xml([deal(amount=100)])}
        missing = self.run_handler([self.SEPTEMBER], files, earlier)["rows"][0]
        self.assertFalse(missing["incomplete"])
        self.assertIn("one year earlier could not be read", missing["warnings"][0])
        down = {**files, "old.": requests.ConnectionError("down")}
        self.assertTrue(self.run_handler([self.SEPTEMBER], down, earlier)["rows"][0]["incomplete"])

    def test_company_without_transactions_needs_no_llm(self):
        result = self.run_handler([self.SEPTEMBER], {"sep.xml": make_xml([])})
        summary = result["rows"][0]["llm_summary"]
        self.assertEqual(summary["status"], "completed")
        self.assertIn("reported no related-party transactions", summary["summary"])
        self.assertEqual(self.llm.calls, [])

    def test_line_with_an_invented_number_is_removed(self):
        invented = "The company had a revenue of Rs. 34,215.00 crore."
        summarize = lambda *lines: RelatedPartySummarizer(FakeLLM(*lines)).summarize(
            {}, "- Sale of goods or services: Rs. 100.00 crore"
        )
        summary = summarize(self.LINE, invented)
        self.assertEqual(
            (summary["status"], summary["summary_lines"]), ("needs_review", [self.LINE])
        )
        # An empty summary must not be stored.
        self.assertEqual(summarize(invented)["status"], "error")

    def test_csv_errors(self):
        with self.assertRaises(NoFilingsError):
            self.run_handler([], {})
        session = FakeSession({"integrated-filing-results": NOT_FOUND_PAGE})
        with self.assertRaises(RelatedPartyCSVError):
            RelatedPartyTransactionsDataHandler(
                output_dir=self.directory, session=session, store=None
            ).handle("ABC", "2026-10-01", "2026-12-19")

    def test_source_is_registered(self):
        self.assertIs(
            SOURCE_HANDLERS["nse/related_party_transactions"], RelatedPartyTransactionsDataHandler
        )


if __name__ == "__main__":
    unittest.main()
