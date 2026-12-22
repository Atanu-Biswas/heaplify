import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from stock_research.agents.finalize_agent.scoring import CRITERIA, total_score
from stock_research.report import build_report as module
from stock_research.report.build_report import build_report, render_html, report_node


def item(text):
    return {"text": text, "sources": ["growth_potential", "W7"]}


def state(**changes):
    score = total_score({name: 70.0 for name in CRITERIA})
    for pillar in score["pillars"].values():
        pillar["criteria"] = {"profit_trend": {"weight": 60, "points": 70.0,
                                               "evidence": "Secret evidence"}}
    return {
        "stock_symbol": "M&M",
        "analysis_date": "2026-12-19",
        "run_id": "2026-12-19-m-m-1",
        "research_status": "partial",
        "errors": ["Secret error"],
        "agent_results": {
            "valuation": {"status": "error", "error": "Secret error"},
            "news": {
                "status": "completed", "company_name": "Mahindra",
                "articles": [{"id": 1, "headline": "<script>alert(1)</script>",
                              "url": "javascript:alert(1)"},
                             {"id": 2, "headline": "<b>Good</b>",
                              "url": "https://www.example.com/a?b=1"}],
            },
            "financial": {"status": "completed", "summary": {"data_confidence": "Secret low"}},
            "growth_potential": {
                "status": "completed", "research": {"stop_reason": "Secret reason"},
                "sources": [{"id": "W7", "title": "Same page",
                             "url": "https://www.example.com/a?b=1"},
                            {"id": "news", "title": "Secret agent", "url": None}],
            },
        },
        "final_report": {
            "score": score, "method": "secretmethod", "failed_agents": ["valuation"],
            "summary_issues": ["Secret issue"], "corrections": [{"problem": "Secret problem"}],
            "summary": {
                "overview": item("The <i>overview</i>"), "strengths": [item("A strength")],
                "concerns": [], "watch_next": [item("The next results")],
                "growth": {"assessment": item("Growth is good"), "drivers": [item("A driver")],
                           "risks": []},
                "valuation": {"assessment": None, "points": [], "analyst_views": []},
            },
        },
        **changes,
    }


class ReportTest(unittest.TestCase):
    def test_public_text_is_in_the_report(self):
        html = render_html(state())
        for text in ("Mahindra", "M&amp;M", "19 December 2026", "70.0", "The &lt;i&gt;overview",
                     "A strength", "Growth is good", "Growth drivers", "A driver",
                     "The next results", "example.com", "not investment advice"):
            with self.subTest(text):
                self.assertIn(text, html)

    def test_nothing_internal_is_in_the_report(self):
        body = render_html(state()).split("<body>")[1]
        for text in ("Secret", "secret", "_", "W7", "weight 25", "neutral", "confidence", "artial",
                     "Completed", "coverage", "Scoring", "Run ", "Growth risks"):
            with self.subTest(text):
                self.assertNotIn(text, body)
        self.assertEqual(body.count("https://www.example.com/a?b=1"), 1)
        self.assertNotIn(">Valuation</h2>", body)

    def test_text_from_the_web_cannot_run_in_the_report(self):
        html = render_html(state())
        self.assertNotIn("<script", html)
        self.assertNotIn("javascript:", html)

    def test_no_score_that_rests_on_too_little(self):
        changed = state()
        changed["final_report"]["score"]["rankable"] = False
        self.assertNotIn("out of 100", render_html(changed))

    def test_no_report_without_checked_text(self):
        update = report_node(state(final_report={"status": "error"}, errors=[]))
        self.assertNotIn("report_files", update)
        self.assertIn("no checked final summary", update["errors"][0])

    def test_files(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(
            "os.environ", {"STOCK_RESEARCH_VFS_ROOT": folder}
        ):
            files = build_report(state())
            self.assertTrue(Path(files["pdf"]).read_bytes().startswith(b"%PDF"))
            self.assertIn("A strength", Path(files["html"]).read_text(encoding="utf-8"))

    def test_failure_keeps_the_analysis(self):
        with patch.object(module, "build_report", side_effect=OSError("disk full")):
            update = report_node(state(research_status="completed"))
        self.assertEqual(update["research_status"], "partial")
        self.assertEqual(update["errors"][0], "Secret error")
        self.assertIn("disk full", update["errors"][1])


if __name__ == "__main__":
    unittest.main()
