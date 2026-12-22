import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

import requests
from langchain_core.messages import AIMessage

from stock_research.data_collection.errors import NoFilingsError
from stock_research.data_collection.providers.nse.business_responsibility_and_sustainability import (
    BusinessResponsibilityCSVError,
    BusinessResponsibilityDataHandler,
)
from stock_research.data_collection.providers.nse.business_responsibility_and_sustainability.facts import (
    build_facts,
    format_quantity,
)
from stock_research.data_collection.providers.nse.business_responsibility_and_sustainability.summarizer import (
    misplaced_numbers,
    missing_points,
    unsupported_praise,
    wrong_directions,
)
from stock_research.data_collection.providers.nse.business_responsibility_and_sustainability.xbrl_parser import (
    BRSRXMLError,
    parse_brsr_xml,
)
from stock_research.data_collection.source_registry import SOURCE_HANDLERS

HEADER = (
    '\ufeff"SYMBOL \n","COMPANY \n","DETAILS \n","FROM YEAR \n","TO YEAR \n",'
    '"ATTACHMENT \n","**XBRL \n","ORIGINAL SUBMISSION DATE \n","LATEST REVISION DATE \n"\n'
)
XML_URL = "https://nsearchives.nseindia.in/corporate/xbrl/BRSR_1.xml"
PDF_URL = "https://nsearchives.nseindia.in/corporate/BRSR_1.pdf"
NULL_PDF = "https://nsearchives.nseindia.in/corporate/null"
NOT_FOUND_PAGE = b"<!DOCTYPE html>\n<html><body>File does not exist</body></html>"


def csv_bytes(pdf=PDF_URL):
    return (
        HEADER
        + f'"ABC","ABC Limited",,2025,2026,"{pdf}","{XML_URL}","02-Jun-2026","-"\n'
    ).encode()


def make_xml(facts):
    """facts: (name, value, unit, year, {axis: member}); year 0 is the current one."""
    contexts, items = {}, []
    facts = [
        ("NameOfTheCompany", "ABC Limited", None, 0, {}),
        ("DateOfEndOfFinancialYear", "2026-03-31", None, 0, {}),
        *facts,
    ]
    for name, value, unit, year, members in facts:
        key = (year, tuple(members.items()))
        context = contexts.setdefault(key, f"c{len(contexts)}")
        unit_text = f' unitRef="{unit}"' if unit else ""
        items.append(f'<b:{name} contextRef="{context}"{unit_text}>{value}</b:{name}>')
    text = ['<x:xbrl xmlns:x="x" xmlns:d="d" xmlns:b="b">']
    for (year, members), context in contexts.items():
        scenario = "".join(
            f'<d:explicitMember dimension="b:{axis}">b:{member}</d:explicitMember>'
            for axis, member in members
        )
        text.append(
            f'<x:context id="{context}"><x:period>'
            f"<x:startDate>{2025 - year}-04-01</x:startDate>"
            f"<x:endDate>{2026 - year}-03-31</x:endDate></x:period>"
            f"<x:scenario>{scenario}</x:scenario></x:context>"
        )
    return "".join([*text, *items, "</x:xbrl>"]).encode()


BASE_FACTS = [
    ("Turnover", "1000000000", "INR", 0, {}),
    ("RevenueFromOperations", "1000000000", "INR", 0, {}),
    ("RevenueFromOperations", "800000000", "INR", 1, {}),
    ("TotalScope1Emissions", "1100", "tCO2e", 0, {}),
    ("TotalScope1Emissions", "1000", "tCO2e", 1, {}),
]


def facts_for(*extra):
    return build_facts(parse_brsr_xml(make_xml([*BASE_FACTS, *extra])))


class FakeSession:
    def __init__(self, pages):
        self.headers, self.pages, self.urls = {}, pages, []

    def get(self, url, timeout=None, stream=False):
        self.urls.append(url)
        content = next((c for part, c in self.pages.items() if part in url), None)
        response = MagicMock()
        response.__enter__.return_value = response
        if content is None:
            response.raise_for_status.side_effect = requests.HTTPError("404")
            return response
        response.content = content
        response.iter_content.return_value = [content]
        return response


class FakeLLM:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def invoke(self, messages):
        self.calls.append(messages)
        lines = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return AIMessage(content=json.dumps({"summary_lines": lines, "follow_up": []}))


class ParserTest(unittest.TestCase):
    def test_years_tables_and_assurance_flags(self):
        parsed = parse_brsr_xml(make_xml([
            ("TotalScope1Emissions", "5", "tCO2e", 0, {}),
            ("TotalScope1Emissions", "4", "tCO2e", 1, {}),
            ("TurnoverRate", "0.1", "pure", 2, {"GenderAxis": "MaleMember"}),
            ("WhetherScope1IsAssuredByAssurer", "true", None, 0, {}),
        ]))
        self.assertEqual(parsed["year_end"], "2026-03-31")
        self.assertEqual(
            parsed["values"]["TotalScope1Emissions"],
            {"unit": "tCO2e", "current": "5", "previous": "4"},
        )
        self.assertEqual(
            parsed["tables"]["GenderAxis"],
            [{"members": {"GenderAxis": "Male"}, "year": "two_years_ago",
              "values": {"TurnoverRate": "0.1"}}],
        )
        self.assertNotIn("WhetherScope1IsAssuredByAssurer", parsed["values"])

    def test_old_misspelled_names(self):
        parsed = parse_brsr_xml(make_xml([
            ("NumberOfCompliantsFiledDuringTheYear", "3", "pure", 0,
             {"CompliantsAxis": "WorkingConditionsCompliantsMember"}),
        ]))
        self.assertEqual(
            parsed["tables"]["ComplaintsAxis"][0]["values"],
            {"NumberOfComplaintsFiledDuringTheYear": "3"},
        )

    def test_escaped_html_becomes_text(self):
        parsed = parse_brsr_xml(make_xml([
            ("NotesPrinciple1ExplanatoryTextBlock",
             "&lt;p&gt;A &amp;amp; B&lt;/p&gt; paid", None, 0, {}),
        ]))
        self.assertEqual(
            parsed["values"]["NotesPrinciple1ExplanatoryTextBlock"]["current"],
            "A & B paid",
        )

    def test_web_page_instead_of_xml(self):
        with self.assertRaisesRegex(BRSRXMLError, "web page"):
            parse_brsr_xml(NOT_FOUND_PAGE)


class FactsTest(unittest.TestCase):
    def test_quantity_format(self):
        self.assertEqual(format_quantity(22631), "22,631")
        self.assertEqual(format_quantity(1884760.27), "18.85 lakh")
        self.assertEqual(format_quantity(2670210000000), "2,67,021.00 crore")

    def test_change_and_calculated_intensity(self):
        text, warnings, _ = facts_for(
            ("TotalScope2Emissions", "900", "tCO2e", 0, {}),
            ("TotalScope2Emissions", "1000", "tCO2e", 1, {}),
        )
        self.assertIn(
            "1,100 tonnes CO2e (previous year: 1,000 tonnes CO2e; increased by 10.00%)", text
        )
        # 2,000 tonnes on Rs. 100 crore, after 2,000 tonnes on Rs. 80 crore.
        self.assertIn(
            "20.00 tonnes CO2e per Rs. 1 crore of revenue "
            "(previous year: 25.00; decreased by 20.00%)", text,
        )
        self.assertEqual(warnings, [])

    def test_energy_units_are_converted(self):
        name = "TotalEnergyConsumedFromRenewableAndNonRenewableSources"
        text, *_ = facts_for((name, "5000000", "Megajoule", 0, {}))
        self.assertIn("Energy used: 5,000 GJ", text)

    def test_missing_units_are_reported(self):
        text, _, must = build_facts(parse_brsr_xml(make_xml([
            ("TotalScope1Emissions", "1100", "pure", 0, {}),
        ])))
        self.assertIn("1,100 (unit not stated in the filing)", text)
        self.assertNotIn("tonnes", text)
        self.assertIn(["unit"], [point["any_of"] for point in must])

    def related_party_facts(self, sales, total):
        return facts_for(
            ("AmountOfSalesToRelatedParties", sales, "INR", 0, {}),
            ("AmountOfTotalSalesForShareOfRelatedPartyTransactions", total, "INR", 0, {}),
        )

    def test_related_party_amounts_in_rupees(self):
        text, warnings, _ = self.related_party_facts("200000000", "1000000000")
        self.assertIn("Sales to related parties: Rs. 20.00 crore", text)
        self.assertEqual(warnings, [])

    def test_related_party_amounts_filed_in_crore_are_converted(self):
        text, warnings, _ = self.related_party_facts("20", "100")
        self.assertIn("Sales to related parties: Rs. 20.00 crore", text)
        self.assertIn("converted", warnings[0])

    def test_related_party_amounts_of_unknown_scale_are_left_out(self):
        text, warnings, _ = self.related_party_facts("13", "7")
        self.assertNotIn("Sales to related parties: Rs.", text)
        self.assertIn("unit is unclear", warnings[0])

    def test_fines(self):
        def fine(number, amount, agency):
            axis = {"PenaltyOrFineAxis": f"PenaltyOrFineDomain{number}"}
            return [
                ("AmountOfFinesOrPenalties", amount, "INR", 0, axis),
                ("NameOfTheRegulatoryOrEnforcementAgenciesOrJudicialInstitutions"
                 "ForPenaltyOrFine", agency, None, 0, axis),
            ]

        text, _, must = facts_for(
            *fine(1, "500000", "SEBI"), *fine(2, "300000", "RBI"), *fine(3, "0", "Nil")
        )
        self.assertIn("Fine or penalty: Rs. 5.00 lakh; authority: SEBI", text)
        self.assertIn("total of the 2 amounts (calculated): Rs. 8.00 lakh", text)
        self.assertIn(["Rs. 5.00 lakh", "Rs. 8.00 lakh"], [point["any_of"] for point in must])
        text, *_ = facts_for(*fine(1, "23.7", "GST"))
        self.assertIn("unit is unclear", text)
        text, *_ = facts_for(*fine(1, "0", "Not Applicable"))
        self.assertIn("none listed", text)

    def test_pay_filed_in_lakh_is_left_out(self):
        text, warnings, _ = facts_for((
            "MedianOfRemunerationOrSalaryOrWagesOfKeyManagerialPersonnel", "986", "INR", 0,
            {"GenderAxis": "MaleMember"},
        ))
        self.assertNotIn("Median yearly pay", text)
        self.assertIn("too small to be rupees", warnings[0])

    def test_court_award_deaths_and_non_compliance_must_be_mentioned(self):
        _, _, must = facts_for(
            ("NotesPrinciple1ExplanatoryTextBlock",
             "A court upheld US$56 million and US$112 million in damages against the Company.", None, 0, {}),
            ("NumberOfFatalities", "2", "pure", 0, {"EmployeesAndWorkersAxis": "WorkersMember"}),
            ("IsTheEntityCompliantWithTheApplicableEnvironmentalLaw", "No", None, 0, {}),
        )
        good = [
            "The court awards are US$56 million and US$112 million.", "Two workers died.",
            "It says it does not comply with environmental law.",
        ]
        self.assertEqual(missing_points(good, must), [])
        self.assertEqual(len(missing_points(["All is well."], must)), 4)
        partly = [good[0].replace(" and US$112 million", ""), *good[1:]]
        self.assertEqual(len(missing_points(partly, must)), 1)

    def test_same_issue_listed_as_risk_and_opportunity_is_merged(self):
        axis = "EntitysMaterialResponsibleBusinessConductIssuesAxis"
        text, *_ = facts_for(*(
            fact
            for number, kind in ((1, "R"), (2, "O"))
            for fact in (
                ("MaterialIssueIdentified", "Cyber Attacks", None, 0, {axis: f"D{number}"}),
                ("IndicateWhetherRiskOrOpportunity", kind, None, 0, {axis: f"D{number}"}),
            )
        ))
        self.assertEqual(text.count("Cyber Attacks"), 1)
        self.assertIn("Cyber Attacks (risk and opportunity)", text)


class ChecksTest(unittest.TestCase):
    SOURCE = (
        "- Employee complaints about working conditions: 1,077 "
        "(previous year: 672; increased by 405)\n"
        "- Scope 1 emissions: 22,631 tonnes (previous year: 20,494.80 tonnes; "
        "increased by 10.42%)\n"
        "- Waste generated: 8,808.40 tonnes (previous year: 9,983 tonnes; "
        "decreased by 11.77%)"
    )

    def test_number_of_another_item(self):
        wrong = ["Health and safety complaints of employees rose to 1,077."]
        self.assertIn("working conditions", misplaced_numbers(wrong, self.SOURCE)[0])
        right = ["Complaints about working conditions rose to 1,077 from 672."]
        self.assertEqual(misplaced_numbers(right, self.SOURCE), [])

    def test_unsupported_praise(self):
        self.assertEqual(
            unsupported_praise([
                "No bribery action, highlighting a clean governance record.",
                "Net worth shows a solid financial footing.",
                "The company targets 100% clean energy by 2030.",
            ]),
            ["clean governance", "solid financial footing"],
        )

    def test_direction_and_swapped_years(self):
        wrong = ["Waste rose by 11.77%.", "Scope 1 emissions went from 22,631 to 20,494.80."]
        self.assertEqual(len(wrong_directions(wrong, self.SOURCE)), 2)
        right = ["Waste fell by 11.77%.", "Scope 1 emissions went from 20,494.80 to 22,631."]
        self.assertEqual(wrong_directions(right, self.SOURCE), [])


class HandlerTest(unittest.TestCase):
    GOOD = [f"ABC Limited reported scope 1 emissions of 1,100 tonnes CO2e, line {i}."
            for i in range(1, 11)] + ["ABC Limited filed its report."] * 12

    def run_handler(self, pages, *replies):
        self.llm = FakeLLM(*(replies or (self.GOOD,)))
        self.session = FakeSession(pages)
        with tempfile.TemporaryDirectory() as folder:
            handler = BusinessResponsibilityDataHandler(
                output_dir=folder, session=self.session, llm_instance=self.llm, store=None
            )
            result = handler.handle("abc", "2025-12-19", "2026-12-19")
            self.assertEqual(
                json.loads(Path(result["json_path"]).read_text())["rows"], result["rows"]
            )
            self.assertTrue(Path(result["yaml_path"]).exists())
        return result

    def test_complete_run(self):
        result = self.run_handler({
            "csv=true": csv_bytes(), ".xml": make_xml(BASE_FACTS), ".pdf": b"%PDF",
        })
        row = result["rows"][0]
        self.assertEqual(row["llm_summary"]["status"], "completed")
        self.assertIsNone(row["xml"]["error"])
        self.assertIsNone(row["pdf"]["error"])
        self.assertIn("symbol=ABC", self.session.urls[0])
        self.assertIn("from_date=19-12-2025", self.session.urls[0])

    def test_missing_pdf_does_not_stop_the_summary(self):
        row = self.run_handler({
            "csv=true": csv_bytes(NULL_PDF), ".xml": make_xml(BASE_FACTS),
        })["rows"][0]
        self.assertEqual(row["llm_summary"]["status"], "completed")
        self.assertIn("no file", row["pdf"]["error"])
        self.assertNotIn(NULL_PDF, self.session.urls)

    def test_missing_xml_is_an_error_without_llm_call(self):
        for page in (None, NOT_FOUND_PAGE):
            pages = {"csv=true": csv_bytes(NULL_PDF)}
            if page:
                pages[".xml"] = page
            row = self.run_handler(pages)["rows"][0]
            self.assertEqual(row["llm_summary"]["status"], "error")
            self.assertEqual(self.llm.calls, [])

    def test_invented_number_is_corrected(self):
        bad = [*self.GOOD[:-1], "The company paid Rs. 999 crore."]
        row = self.run_handler(
            {"csv=true": csv_bytes(NULL_PDF), ".xml": make_xml(BASE_FACTS)}, bad, self.GOOD
        )["rows"][0]
        self.assertEqual(row["llm_summary"]["status"], "completed")
        self.assertIn("999 crore", self.llm.calls[1][-1].content)

    def test_no_reports_and_blocked_request(self):
        with self.assertRaises(NoFilingsError):
            self.run_handler({"csv=true": HEADER.encode()})
        with self.assertRaises(BusinessResponsibilityCSVError) as caught:
            self.run_handler({"csv=true": NOT_FOUND_PAGE})
        self.assertNotIsInstance(caught.exception, NoFilingsError)

    def test_filing_key_and_dates(self):
        row = BusinessResponsibilityDataHandler._parse_csv(csv_bytes())[0]
        filing = BusinessResponsibilityDataHandler._to_filing(row)
        self.assertEqual(filing.key, "2025-26")
        self.assertEqual(filing.published_at.isoformat(), "2026-06-02T00:00:00+05:30")
        revised = BusinessResponsibilityDataHandler._to_filing(
            {**row, "LATEST REVISION DATE": "05-Jul-2026"}
        )
        self.assertEqual(revised.published_at.month, 7)
        self.assertNotEqual(filing.fingerprint, revised.fingerprint)

    def test_registered(self):
        self.assertIs(
            SOURCE_HANDLERS["nse/business_responsibility_and_sustainability"],
            BusinessResponsibilityDataHandler,
        )


if __name__ == "__main__":
    unittest.main()
