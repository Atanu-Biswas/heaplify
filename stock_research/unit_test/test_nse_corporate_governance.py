import json
import tempfile
import unittest
from pathlib import Path

import yaml
from langchain_core.messages import AIMessage

from stock_research.data_collection.providers.nse.corporate_governance.data_handeler import (
    CorporateGovernanceCSVError,
    CorporateGovernanceDataHandler,
)


class MockResponse:
    def __init__(self, content: bytes, status_code: int = 200):
        self.content = content
        self.status_code = status_code
        self.text = content.decode("utf-8", errors="replace")

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class MockSession:
    def __init__(self, responses):
        self.headers = {}
        self.responses = list(responses)

    def get(self, url, timeout, headers=None):
        return self.responses.pop(0)


def make_report(line_count, line="The board has 14 directors."):
    return json.dumps({
        "summary_lines": [line] * line_count,
        "key_amounts": [],
        "compliance_status": "compliant",
        "discrepancies": [],
        "follow_up": [],
        "source_consistency": "consistent",
    })


class MockSummaryLLM:
    """Replies in order, repeating the last reply."""

    def __init__(self, *replies):
        self.replies = replies or (make_report(25),)
        self.calls = []

    def invoke(self, messages):
        self.calls.append(messages)
        index = min(len(self.calls), len(self.replies)) - 1
        return AIMessage(content=self.replies[index])


HTML = (
    b"<table><tr><td>Penalty</td><td>Penalty of Rs. 3,00,000 under the "
    b"Customs Act</td></tr></table>"
)
XML = b'<xbrl><Fine contextRef="Penalty1" unitRef="INR">300000</Fine></xbrl>'


class CorporateGovernanceDataHandlerTests(unittest.TestCase):
    def test_filter_rows_keeps_every_filing_of_the_symbol(self):
        handler = CorporateGovernanceDataHandler(store=None, output_dir="/tmp/nse-test")
        rows = [
            {"SYMBOL": "RELIANCE", "QUARTER END DATE": "30-SEP-2026"},
            {"SYMBOL": "MOLBIO", "QUARTER END DATE": "30-SEP-2026"},
            # A late or revised filing for an older quarter must not be dropped.
            {"SYMBOL": "RELIANCE", "QUARTER END DATE": "30-JUN-2025"},
        ]
        filtered = handler._filter_rows(rows, "reliance")
        self.assertEqual(filtered, [rows[0], rows[2]])

    def _summarize(self, llm):
        handler = CorporateGovernanceDataHandler(
            store=None,
            output_dir="/tmp/nse-test",
            llm_instance=llm,
        )
        return handler._summarize_row(
            {"SYMBOL": "RELIANCE"},
            handler._parse_html(HTML),
            handler._parse_xml(XML),
        )

    def test_summary_sends_all_three_sources(self):
        llm = MockSummaryLLM()
        result = self._summarize(llm)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["summary_line_count"], 25)
        self.assertEqual(len(result["summary"].splitlines()), 25)
        prompt = llm.calls[0][1].content
        self.assertIn('"SYMBOL": "RELIANCE"', prompt)
        self.assertIn("Penalty | Penalty of Rs. 3,00,000", prompt)
        self.assertIn("[Penalty1]\nFine: 300000 INR", prompt)

    def test_short_summary_is_retried(self):
        llm = MockSummaryLLM(make_report(6), make_report(22))
        result = self._summarize(llm)
        self.assertEqual(len(llm.calls), 2)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["summary_line_count"], 22)

    def test_invented_amount_is_flagged(self):
        good = self._summarize(
            MockSummaryLLM(make_report(20, "Penalty of Rs. 3,00,000."))
        )
        self.assertEqual(good["status"], "completed")
        bad = self._summarize(
            MockSummaryLLM(make_report(20, "Penalty of Rs. 9,99,000."))
        )
        self.assertEqual(bad["status"], "needs_review")
        self.assertIn("Rs. 9,99,000", bad["validation_issues"][0])

    def test_missing_penalty_amount_is_flagged(self):
        handler = CorporateGovernanceDataHandler(store=None, output_dir="/tmp/nse-test")
        report = json.loads(make_report(20, "A penalty of Rs. 25,000."))
        fines = ["Penalty of Rs. 25,000 and redemption fine of \nRs. 60,000"]
        issues = handler._validate_report(report, fines[0], fines)
        self.assertEqual(len(issues), 1)
        self.assertIn("missing from summary_lines: Rs. 60,000", issues[0])

    def test_computed_facts_count_only_this_quarter(self):
        handler = CorporateGovernanceDataHandler(store=None, output_dir="/tmp/nse-test")

        def meeting(number, quarter, day, present):
            context = f"MeetingComit{number}"
            return (
                f'<NameOfCommittee contextRef="D_{context}">Audit Committee'
                f"</NameOfCommittee>"
                f'<DatesOfMeetingOfTheCommittee{quarter} contextRef="{context}">'
                f"{day}</DatesOfMeetingOfTheCommittee{quarter}>"
                f'<TotalNumberOfDirectorsAsOnDateOfTheMeeting contextRef="{context}">'
                f"3</TotalNumberOfDirectorsAsOnDateOfTheMeeting>"
                f"<NumberOfDirectorPresentInMeetingOfCommitteeAllDirectors"
                f'IncludingIndependentDirector contextRef="{context}">{present}'
                f"</NumberOfDirectorPresentInMeetingOfCommitteeAllDirectors"
                f"IncludingIndependentDirector>"
            )

        facts = handler._computed_facts(handler._parse_xml((
            "<xbrl>"
            + meeting(1, "InThePreviousQuarter", "2026-04-14", 3)
            + meeting(2, "InTheRelevantQuarter", "2026-07-14", 2)
            + "</xbrl>"
        ).encode()))
        self.assertIn(
            "Audit Committee meetings held this quarter: exactly 1 - "
            "2026-07-14 (2 of 3 directors present)",
            facts,
        )
        self.assertNotIn("2026-04-14", facts)

    def test_invalid_json_reports_error(self):
        llm = MockSummaryLLM("not json")
        result = self._summarize(llm)
        self.assertEqual(len(llm.calls), 3)
        self.assertEqual(result["status"], "error")

    def test_one_failed_download_does_not_stop_other_rows(self):
        csv_content = (
            "SYMBOL,QUARTER END DATE,TYPE OF SUBMISSION,DETAILS,XBRL\n"
            "RELIANCE,30-SEP-2026,New,https://e.test/1.html,https://e.test/1.xml\n"
            "TCS,30-SEP-2026,New,https://e.test/2.html,https://e.test/2.xml\n"
            "RELIANCE,30-JUN-2026,New,https://e.test/3.html,https://e.test/3.xml\n"
        ).encode()
        session = MockSession([
            MockResponse(csv_content),
            MockResponse(HTML), MockResponse(b""),
            MockResponse(HTML), MockResponse(XML),
        ])
        with tempfile.TemporaryDirectory() as temp_dir:
            result = CorporateGovernanceDataHandler(
                store=None,
                output_dir=temp_dir,
                session=session,
                llm_instance=MockSummaryLLM(),
            ).handle("RELIANCE", "2025-12-19", "2026-12-19")
        self.assertEqual(result["filtered_row_count"], 2)
        self.assertIn("empty", result["rows"][0]["xml"]["error"])
        self.assertIsNone(result["rows"][1]["xml"]["error"])
        for row in result["rows"]:
            self.assertEqual(row["llm_summary"]["status"], "completed")

    def test_csv_download_empty_raises(self):
        session = MockSession([MockResponse(b"", 200)])
        handler = CorporateGovernanceDataHandler(
            store=None,
            output_dir="/tmp/nse-test",
            session=session,
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaises(CorporateGovernanceCSVError):
                handler._download_csv(
                    "https://example.test/results.csv",
                    Path(temp_dir) / "results.csv",
                )

    def test_parse_xml_and_html(self):
        handler = CorporateGovernanceDataHandler(store=None, output_dir="/tmp/nse-test")
        xml = (
            b'<xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance">'
            b'<xbrli:context id="I2026"></xbrli:context>'
            b'<fact contextRef="I2026" unitRef="INR">123</fact>'
            b'</xbrl>'
        )
        parsed_xml = handler._parse_xml(xml)
        self.assertEqual(parsed_xml["context_count"], 1)
        self.assertEqual(parsed_xml["facts"][0]["value"], "123")

        parsed_html = handler._parse_html(
            b"<html><table><tr><th>Metric</th><th>Value</th></tr>"
            b"<tr><td>Revenue</td><td>599012</td></tr></table></html>"
        )
        self.assertIn("Revenue", parsed_html["text"])
        self.assertEqual(parsed_html["tables"][0][0], "Metric")

    def test_live_reliance_flow(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            handler = CorporateGovernanceDataHandler(
                store=None,
                output_dir=temp_dir,
                llm_instance=MockSummaryLLM(),
            )
            result = handler.handle(
                "RELIANCE",
                "2025-12-19",
                "2026-12-19",
            )
            self.assertEqual(result["symbol"], "RELIANCE")
            self.assertGreater(result["filtered_row_count"], 0)
            self.assertTrue(Path(result["json_path"]).exists())
            self.assertTrue(Path(result["yaml_path"]).exists())
            dumped = json.loads(
                Path(result["json_path"]).read_text(encoding="utf-8")
            )
            yaml_dumped = yaml.safe_load(
                Path(result["yaml_path"]).read_text(encoding="utf-8")
            )
            self.assertEqual(dumped["symbol"], "RELIANCE")
            self.assertEqual(dumped, yaml_dumped)
            for row in dumped["rows"]:
                self.assertIn("html", row)
                self.assertIn("xml", row)
                self.assertIsNone(row["html"]["error"])
                self.assertIsNone(row["xml"]["error"])
                # The canned mock text cannot contain the real penalty amounts,
                # so only the line count is checked here, not the status.
                self.assertEqual(row["llm_summary"]["summary_line_count"], 25)


if __name__ == "__main__":
    unittest.main()
