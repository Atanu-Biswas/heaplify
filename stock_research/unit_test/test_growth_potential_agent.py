import json
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

import requests
from langchain_core.messages import AIMessage

from stock_research.agents.growth_potential_agent import growth_potential_agent as module
from stock_research.agents.growth_potential_agent.growth_potential_agent import (
    MAX_ROUNDS,
    check_report,
    collect_known_findings,
    growth_potential_agent,
    research,
)
from stock_research.agents.util import web_search
from stock_research import progress
from stock_research.agents.util.web_search import WebSearchError, search_web
from stock_research.graph import build_research_graph

COMPANY = {"symbol": "ABC", "name": "ABC Industries Limited", "today": "2026-12-19"}


def item(text="Revenue grew 12% in Q2 FY27.", *sources):
    return {"text": text, "sources": list(sources or ("W1",))}


def report(**changes):
    return {
        "growth_potential": "moderate",
        "confidence": "medium",
        "headline": item(),
        "conclusion": item(),
        "current_growth": [item(), item("Revenue grew 12%.")],
        "growth_drivers": [item(), item("Revenue grew 12%.")],
        "growth_risks": [item(), item("Revenue grew 12%.")],
        "analyst_views": [item()],
        "watch_next": [],
        "not_found": ["Order book"],
        **changes,
    }


def web_page(url, content="Revenue grew 12% in Q2 FY27."):
    return {"title": f"Title of {url}", "url": url, "content": content}


class FakeLLM:
    """Answers by the skill in the system prompt and remembers every request."""

    def __init__(self, searches=None, reports=None):
        self.searches = searches or (lambda number: [f"topic{number} subject{number}"])
        self.reports = list(reports or [report()])
        self.plans, self.writes = [], []

    def invoke(self, messages):
        skill = messages[0].content[:60]
        if "Growth Potential Report" in skill:
            self.writes.append(messages)
            answer = self.reports.pop(0) if len(self.reports) > 1 else self.reports[0]
        elif "Fact-Check" in skill:
            answer = {"statements": []}
        else:
            self.plans.append(messages[1].content)
            answer = {"searches": [
                {"topic": "t", "question": "q", "query": query}
                for query in self.searches(len(self.plans))
            ]}
        return AIMessage(content=json.dumps(answer))


class ResearchLoopTest(unittest.TestCase):
    def run_research(self, llm, search):
        with patch.object(module, "search_web", side_effect=search) as mock:
            return research(COMPANY, [], llm), mock

    def test_never_more_than_the_round_limit(self):
        # The LLM always wants more and every search finds something new.
        llm = FakeLLM(lambda number: [f"topic{number}x{i} subject{number}x{i}" for i in range(20)])
        found, search = self.run_research(llm, lambda query: [web_page(query)])
        self.assertEqual(found["rounds"], MAX_ROUNDS)
        self.assertEqual(MAX_ROUNDS, 3)
        self.assertEqual(len(llm.plans), 3)
        self.assertEqual(search.call_count, 6 + 3 + 3)
        self.assertEqual(found["stop_reason"], "round limit reached")

    def test_stops_when_nothing_is_missing(self):
        llm = FakeLLM(lambda number: ["results growth"] if number == 1 else [])
        found, _ = self.run_research(llm, lambda query: [web_page(query)])
        self.assertEqual((found["rounds"], found["stop_reason"]),
                         (1, "nothing important missing"))

    def test_repeated_search_is_not_run_again(self):
        llm = FakeLLM(lambda number: ["ABC results Q2 FY27", "Q2 FY27 abc RESULTS"])
        found, search = self.run_research(llm, lambda query: [web_page(query)])
        self.assertEqual(search.call_count, 1)
        self.assertEqual(found["rounds"], 1)

    def test_slow_search_does_not_hold_up_the_round(self):
        release = threading.Event()

        def search(query):
            if "slow" in query:
                release.wait(5)
                return [web_page("late")]
            return [web_page(query)]

        llm = FakeLLM(lambda number: ["fast results", "slow outlook"] if number == 1 else [])
        events = []
        started = time.monotonic()
        try:
            with (patch.object(module, "ROUND_SEARCH_SECONDS", 0.2),
                  progress.agent_scope(lambda *event: events.append((*event, {})[:4]), "growth")):
                found, _ = self.run_research(llm, search)
        finally:
            release.set()
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual([page["url"] for page in found["pages"]], ["fast results"])
        self.assertIn("slow outlook", found["errors"][0])
        states = {detail["search"]: detail["state"] for _, _, _, detail in events if "search" in detail}
        self.assertEqual(states, {"fast results": "searching", "slow outlook": "skipped"})
        self.assertEqual([item["pages_found"] for item in found["searched"]], [1, 0])

    def test_stops_when_a_round_finds_no_new_page(self):
        found, _ = self.run_research(FakeLLM(), lambda query: [web_page("same")])
        self.assertEqual((found["rounds"], found["stop_reason"]), (2, "no new pages found"))
        self.assertEqual([page["id"] for page in found["pages"]], ["W1"])

    def test_failed_search_is_recorded_and_others_continue(self):
        def search(query):
            if query.startswith("bad"):
                raise WebSearchError("no connection")
            return [web_page(query)]

        llm = FakeLLM(lambda number: ["bad one", "good two"] if number == 1 else [])
        found, _ = self.run_research(llm, search)
        self.assertEqual(found["errors"], ["no connection"])
        self.assertEqual([entry["pages_found"] for entry in found["searched"]], [0, 1])

    def test_later_rounds_see_what_was_found(self):
        llm = FakeLLM()
        self.run_research(llm, lambda query: [web_page(query, "Order book of 500 crore")])
        self.assertNotIn("Order book", llm.plans[0])
        self.assertIn("Order book", llm.plans[1])


class ReportCheckTest(unittest.TestCase):
    sources = [{"id": "W1", "date": None, "headline": "Results",
                "content": "Revenue grew 12% in Q2 FY27.", "url": "u"}]

    def test_valid_report(self):
        checked, issues = check_report(report(), self.sources, FakeLLM())
        self.assertEqual(issues, [])
        self.assertEqual(checked["not_found"], ["Order book"])

    def test_invented_number_and_unknown_source_are_removed(self):
        bad = report(growth_drivers=[
            item(), item("Revenue grew 12%."), item("Revenue will grow 45%."),
            item("Revenue grew.", "W9"),
        ])
        checked, issues = check_report(bad, self.sources, FakeLLM())
        self.assertEqual(len(checked["growth_drivers"]), 2)
        self.assertEqual(len(issues), 2)

    def test_statement_the_fact_check_rejects_is_removed(self):
        with patch.object(module, "find_wrong_statements", return_value={0: "not in W1"}):
            checked, issues = check_report(report(), self.sources, FakeLLM())
        self.assertIsNone(checked["headline"])
        self.assertIn("not in W1", issues[0])

    def test_thin_report_and_unknown_label(self):
        _, issues = check_report(
            report(growth_risks=[], growth_potential="buy"), self.sources, FakeLLM()
        )
        self.assertEqual(len(issues), 2)


class AgentTest(unittest.TestCase):
    def run_agent(self, llm, search=lambda query: [web_page("u")], agent_results=None):
        with (
            patch.object(module.LLMInstanceFactory, "create_open_router_llm_instance",
                         return_value=llm),
            patch.object(module, "search_web", side_effect=search),
        ):
            update = growth_potential_agent({
                "stock_symbol": "abc", "analysis_date": "2026-12-19",
                "agent_results": agent_results or {},
            })
        self.assertEqual(list(update), ["agent_results"])
        return update["agent_results"]["growth_potential"]

    def test_completed_with_cited_sources(self):
        result = self.run_agent(FakeLLM())
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["stock_symbol"], "ABC")
        self.assertEqual(result["sources"], [{"id": "W1", "title": "Title of u", "url": "u"}])

    def test_report_is_corrected_once(self):
        llm = FakeLLM(reports=[report(headline=item("Growth of 99%.")), report()])
        result = self.run_agent(llm)
        self.assertEqual((result["status"], len(llm.writes)), ("completed", 2))
        self.assertIn("99", llm.writes[1][-1].content)

    def test_lasting_problem_gives_partial_result(self):
        llm = FakeLLM(reports=[report(headline=item("Growth of 99%."))])
        result = self.run_agent(llm)
        self.assertEqual((result["status"], len(llm.writes)), ("partial", 2))
        self.assertIsNone(result["summary"]["headline"])

    def test_no_pages_is_an_error_and_not_a_report_from_memory(self):
        def search(query):
            raise WebSearchError("no connection")

        llm = FakeLLM()
        result = self.run_agent(llm, search)
        self.assertEqual((result["status"], llm.writes), ("error", []))
        self.assertIn("no connection", result["research"]["errors"])

    def test_findings_of_other_agents_are_used(self):
        results = {
            "financial": {"summary": {"text": "Margin was 18%"}},
            "valuation": {"status": "error"},
            "management_governance": {"sources": {
                "brsr": {"records": [{"summary": "Newest filing"}, {"summary": "Old filing"}]},
                "empty": {"records": []},
            }},
        }
        findings = collect_known_findings(results)
        self.assertEqual([entry["id"] for entry in findings],
                         ["financial", "management_governance"])
        self.assertNotIn("Old filing", findings[1]["content"])
        llm = FakeLLM()
        self.run_agent(llm, agent_results=results)
        self.assertIn("Margin was 18%", llm.plans[0])
        self.assertIn("Margin was 18%", llm.writes[0][1].content)

    def test_runs_after_the_other_agents(self):
        edges = {(edge.source, edge.target) for edge in build_research_graph().get_graph().edges}
        self.assertIn(("news", "growth_potential"), edges)
        self.assertIn(("growth_potential", "finalize"), edges)
        self.assertNotIn(("__start__", "growth_potential"), edges)


class WebSearchTest(unittest.TestCase):
    def search(self, response=None, error=None):
        with (
            patch.object(web_search.settings, "OPEN_ROUTER_API_KEY", "key"),
            patch.object(web_search.settings, "OPEN_ROUTER_SUMMARY_MODEL", "model"),
            patch.object(web_search.requests, "post", side_effect=error,
                         return_value=MagicMock(**{"json.return_value": response})) as post,
        ):
            return search_web("query"), post

    def test_pages_come_from_the_citations(self):
        def citation(url, content):
            return {"url_citation": {"url": url, "title": "A\n title", "content": content}}

        pages, post = self.search({"choices": [{"message": {
            "content": "An answer that is ignored",
            "annotations": [citation("a", "x" * 9_000), citation("a", "again"),
                            citation("b", "")],
        }}]})
        self.assertEqual([(page["url"], page["title"]) for page in pages], [("a", "A title")])
        self.assertEqual(len(pages[0]["content"]), web_search.MAX_PAGE_CHARACTERS)
        self.assertEqual(post.call_args.kwargs["json"]["tools"][0]["type"],
                         "openrouter:web_search")

    def test_nothing_found(self):
        pages, _ = self.search({"choices": [{"message": {"content": "None"}}]})
        self.assertEqual(pages, [])

    def test_the_live_view_learns_pages_tokens_and_cost(self):
        events = []
        response = {"choices": [{"message": {"annotations": [
            {"url_citation": {"url": "a", "title": "A", "content": "text"}}]}}],
            "usage": {"prompt_tokens": 1800, "completion_tokens": 120, "cost": 0.02}}
        with progress.agent_scope(lambda *event: events.append(event), "growth_potential"):
            self.search(response)
        (agent, kind, message, detail), = events
        self.assertEqual((agent, kind, message), ("growth_potential", "step", "Found 1 page for: query"))
        self.assertEqual({key: detail[key] for key in ("search", "state", "pages", "input_tokens",
                                                       "output_tokens", "cost")},
                         {"search": "query", "state": "done", "pages": 1, "input_tokens": 1800,
                          "output_tokens": 120, "cost": 0.02})

    def test_failures_become_one_error_type(self):
        with self.assertRaises(WebSearchError):
            self.search(error=requests.ConnectionError("down"))
        with self.assertRaises(WebSearchError):
            self.search({"error": "no credit"})


if __name__ == "__main__":
    unittest.main()
