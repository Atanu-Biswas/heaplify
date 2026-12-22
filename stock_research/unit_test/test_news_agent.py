import json
import unittest
from datetime import date
from unittest.mock import MagicMock, patch

import requests
from langchain_core.messages import AIMessage

from stock_research.agents.news_agent import news_agent as module
from stock_research.agents.news_agent.news_agent import (
    check_summary,
    missing_parts,
    news_agent,
    select_articles,
)
from stock_research.agents.news_agent.yahoo_news_scraper import scrape_news
from stock_research.agents.util.source_checks import item_issues
from stock_research.graph import AGENT_NODES, build_research_graph

HOST = "https://finance.yahoo.com"
TODAY = date(2026, 12, 19)


def listing(yahoo_symbol, *names, company="ABC Industries Limited"):
    links = "".join(
        f'<a href="{HOST}/markets/articles/{name}.html?x=1">Headline of article {name}</a>'
        for name in names
    )
    return (
        f"<html><title>{company} ({yahoo_symbol}) Latest News</title>"
        f'<a href="/quote/OTHER">Not an article link</a>{links}</html>'
    )


def page(headline, day, body):
    data = {"@type": "NewsArticle", "headline": headline,
            "datePublished": f"{day}T10:00:00.000Z", "articleBody": body}
    return f'<html><script type="application/ld+json">{json.dumps(data)}</script></html>'


class FakeSession:
    def __init__(self, pages):
        self.headers, self.pages, self.urls = {}, pages, []

    def get(self, url, timeout=None):
        self.urls.append(url)
        content = next((c for part, c in self.pages.items() if part in url), 404)
        response = MagicMock(status_code=200, text=content)
        if isinstance(content, int):
            response.status_code = content
            response.raise_for_status.side_effect = requests.HTTPError(
                str(content), response=MagicMock(status_code=content)
            )
        return response


def scrape(pages, **options):
    session = FakeSession(pages)
    return scrape_news("ABC", delay=0, session=session, **options), session


class ScraperTest(unittest.TestCase):
    def test_both_exchanges_without_duplicates_newest_first(self):
        result, session = scrape({
            "ABC.NS": listing("ABC.NS", "one", "two"),
            "ABC.BO": listing("ABC.BO", "one", "three"),
            "one.html": page("First story", "2026-10-01", "Text one"),
            "two.html": page("Second story", "2026-12-01", "Text two"),
            # The same story under another address
            "three.html": page("Second  Story", "2026-12-01", "Text two"),
        })
        self.assertEqual(result["company_name"], "ABC Industries Limited")
        self.assertEqual(
            [article["headline"] for article in result["articles"]],
            ["Second story", "First story"],
        )
        self.assertEqual(sum("one.html" in url for url in session.urls), 1)
        self.assertEqual(result["errors"], [])

    def test_limit_takes_articles_of_both_exchanges(self):
        _, session = scrape({
            "ABC.NS": listing("ABC.NS", "n1", "n2", "n3"), "ABC.BO": listing("ABC.BO", "b1"),
            "/articles/": page("A story", "2026-12-01", "Text"),
        }, max_articles=2)
        self.assertEqual([url[-7:-5] for url in session.urls[2:]], ["n1", "b1"])

    def test_stops_when_yahoo_blocks(self):
        result, session = scrape({
            "ABC.NS": listing("ABC.NS", "one", "two", "three"), "ABC.BO": 404,
            "one.html": page("First story", "2026-10-01", "Text"), "two.html": 429,
        })
        self.assertEqual(len(result["articles"]), 1)
        self.assertFalse(any("three.html" in url for url in session.urls))
        self.assertTrue(any("429" in error for error in result["errors"]))

    def test_unknown_symbol_and_consent_page_are_errors(self):
        for pages in ({}, {"ABC.": "<html><title>Yahoo consent</title></html>"}):
            with self.assertRaises(RuntimeError):
                scrape(pages)


def article(headline, content="", day="2026-12-01", url="u"):
    return {"headline": headline, "content": content, "date": f"{day}T10:00:00Z", "url": url}


class SelectionTest(unittest.TestCase):
    def select(self, symbol, name, *articles):
        return [a["headline"] for a in select_articles(list(articles), symbol, name, TODAY)]

    def test_same_letters_are_not_enough(self):
        self.assertEqual(
            self.select(
                "M&M", "Mahindra & Mahindra Limited",
                article("Mars launches dye-free M&M's"),
                article("Mahindra and Mahindra profit rises"),
                article("M&M sales rise", "Mahindra sold more tractors"),
            ),
            ["Mahindra and Mahindra profit rises", "M&M sales rise"],
        )

    def test_ticker_or_name_in_text(self):
        name = "Tata Consultancy Services Limited"
        self.assertEqual(
            self.select(
                "TCS", name, article("India's IT deals", "TCS closed a takeover."),
                article("Tata Consultancy Services wins order"), article("AMD launches chip"),
                article("TCS old news", day="2025-01-01"),
            ),
            ["India's IT deals", "Tata Consultancy Services wins order"],
        )


ARTICLES = [
    {"id": 1, "date": "2026-12-01", "headline": "ABC wins order", "label": "main", "url": "u1",
     "content": "ABC Industries won an order of 200 MW worth $373 million on November 28."},
    {"id": 2, "date": "2026-11-02", "headline": "Market report", "label": "fact", "url": "u2",
     "content": "Shares of ABC Industries fell 4.5%."},
]


def event(text="ABC won an order of 200 MW on November 28.", sources=(1,), **other):
    return {"event": text, "why_it_matters": "It adds revenue.", "category": "orders",
            "impact": "positive", "importance": "high", "sources": list(sources), **other}


def report(*events, **other):
    return {
        "overview": {"text": "ABC won a large order.", "sources": [1]},
        "overall_sentiment": "positive",
        "sentiment_reason": {"text": "The order is large.", "sources": [1]},
        "key_events": list(events) or [event()],
        "positive_factors": [], "risk_factors": [], "watch_next": [],
        "not_used": [{"id": 2, "reason": "only a share price"}],
        **other,
    }


class CheckTest(unittest.TestCase):
    def test_good_report_gets_dates_from_the_articles(self):
        # A date written by the LLM must not replace the one of the articles.
        summary, issues = check_summary(
            report(event(sources=(1, 2), first_reported="2020-01-01")), ARTICLES
        )
        self.assertEqual(issues, [])
        self.assertEqual(
            (summary["key_events"][0]["first_reported"],
             summary["key_events"][0]["last_reported"]),
            ("2026-11-02", "2026-12-01"),
        )

    def test_faulty_events_are_removed(self):
        for bad in (
            event("ABC won an order of 250 MW."),  # number
            event("ABC won an order on October 5."),  # date
            event(sources=(7,)), event(sources=()), event(category="gossip"),
        ):
            summary, issues = check_summary(report(event(), bad), ARTICLES)
            self.assertEqual(len(issues), 1, bad)
            self.assertEqual(len(summary["key_events"]), 1)

    def test_every_article_must_be_accounted_for(self):
        summary, _ = check_summary(report(not_used=[]), ARTICLES)
        self.assertEqual(len(missing_parts(summary, ARTICLES)), 1)
        summary, _ = check_summary(report(), ARTICLES)
        self.assertEqual(missing_parts(summary, ARTICLES), [])


class FakeLLM:
    """Answers each skill with its own list of replies; the last one repeats."""

    def __init__(self, labels=None, reports=None, checks=None):
        self.replies = {
            "News Relevance": [{"articles": [
                {"id": number, "label": label}
                for number, label in (labels or {1: "main", 2: "fact"}).items()
            ]}],
            "News & Events": reports or [report()],
            "Fact-Check": checks or [{"statements": []}],
        }
        self.calls = {name: [] for name in self.replies}

    def invoke(self, messages):
        name = next(name for name in self.replies if name in messages[0].content[:60])
        self.calls[name].append(messages)
        replies = self.replies[name]
        reply = replies.pop(0) if len(replies) > 1 else replies[0]
        if isinstance(reply, Exception):
            raise reply
        return AIMessage(content=reply if isinstance(reply, str) else json.dumps(reply))


class AgentTest(unittest.TestCase):
    def run_agent(self, llm, articles=None, errors=()):
        news = {
            "company_name": "ABC Industries Limited", "errors": list(errors),
            "articles": [
                {**a, "date": f"{a['date']}T10:00:00Z"} for a in ARTICLES
            ] if articles is None else articles,
        }
        state = {"stock_symbol": "abc", "analysis_date": "2026-12-19", "agent_results": {}}
        with (
            patch.object(module.LLMInstanceFactory, "create_open_router_llm_instance",
                         return_value=llm),
            patch.object(module, "scrape_news", return_value=news),
        ):
            update = news_agent(state)
        self.assertEqual(list(update), ["agent_results"])
        json.dumps(update)
        return update["agent_results"]["news"]

    def test_summary_is_returned_in_the_state(self):
        result = self.run_agent(FakeLLM())
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["stock_symbol"], "ABC")
        self.assertEqual(result["summary"]["key_events"][0]["sources"], [1])
        self.assertEqual([a["url"] for a in result["articles"]], ["u1", "u2"])
        self.assertNotIn("content", result["articles"][0])

    def test_unrelated_articles_never_reach_the_summary(self):
        llm = FakeLLM({1: "main", 2: "unrelated"}, [report(not_used=[])])
        result = self.run_agent(llm)
        self.assertEqual(len(result["articles"]), 1)
        self.assertNotIn("Market report", llm.calls["News & Events"][0][1].content)
        self.assertEqual(self.run_agent(FakeLLM({1: "passing", 2: "unrelated"}))["status"],
                         "no_news")

    def test_mistakes_are_sent_back_for_correction(self):
        llm = FakeLLM(reports=["no json", report(event("ABC won 999 MW.")), report()])
        self.assertEqual(self.run_agent(llm)["status"], "completed")
        self.assertIn("999", llm.calls["News & Events"][2][-1].content)

    def test_correction_adds_and_never_loses_events(self):
        second = event("Shares fell 4.5%.", (2,), importance="low")
        repeated = event("ABC won the 200 MW order.", (1,))
        llm = FakeLLM(reports=[
            report(not_used=[]), {"key_events": [repeated, second]},
        ])
        result = self.run_agent(llm)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(
            [item["event"] for item in result["summary"]["key_events"]],
            [event()["event"], second["event"]],
        )

    def test_article_about_the_company_is_not_left_out_at_first(self):
        left_out = report(
            event("Shares fell 4.5%.", (2,)), not_used=[{"id": 1, "reason": "dull"}]
        )
        llm = FakeLLM(reports=[left_out, report()])
        self.assertEqual(len(self.run_agent(llm)["summary"]["key_events"]), 2)

    def test_statement_found_wrong_by_the_fact_check_is_removed(self):
        # Statements: 1 overview, 2 sentiment reason, 3 first event
        wrong = {"statements": [{"id": 3, "verdict": "wrong", "correction": "only planned"}]}
        result = self.run_agent(FakeLLM(checks=[wrong]))
        self.assertEqual((result["status"], result["summary"]["key_events"]), ("partial", []))
        self.assertIn("article 1", result["validation_issues"][0])

    def test_failed_fact_check_is_reported_and_keeps_the_summary(self):
        result = self.run_agent(FakeLLM(checks=[RuntimeError("down")]))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(len(result["summary"]["key_events"]), 1)

    def test_problems_are_returned_and_not_raised(self):
        self.assertEqual(self.run_agent(FakeLLM(), articles=[])["status"], "no_news")
        self.assertEqual(
            self.run_agent(FakeLLM(), articles=[], errors=["blocked"])["status"], "error"
        )
        result = self.run_agent(FakeLLM(reports=[RuntimeError("LLM down")]))
        self.assertEqual(result["status"], "error")
        self.assertIn("LLM down", result["error"])
        with patch.object(module.settings, "OPEN_ROUTER_API_KEY", None):
            result = news_agent({"stock_symbol": "ABC", "agent_results": {}})
        self.assertEqual(result["agent_results"]["news"]["status"], "error")

    def test_agent_is_in_the_graph(self):
        self.assertIs(AGENT_NODES["news"], news_agent)

    def test_graph_accepts_run_ids_of_parallel_agents(self):
        def agent(name):
            return lambda state: {"agent_results": {name: {}}, "run_id": f"run-{name}"}

        with (
            patch.dict(AGENT_NODES, {name: agent(name) for name in AGENT_NODES}),
            patch("stock_research.graph.growth_potential_agent", lambda state: {}),
            patch("stock_research.graph.report_node", lambda state: {}),
        ):
            result = build_research_graph().invoke({"stock_symbol": "ABC", "agent_results": {}})
        self.assertEqual(set(result["agent_results"]), set(AGENT_NODES))
        self.assertTrue(result["run_id"].startswith("run-"))

    def test_other_ways_to_write_dates_and_numbers(self):
        sources = {1: {"id": 1, "date": None, "headline": "",
                       "content": "On 30-JUN-2026 and 2026-09-15: Q2 2027 value 1686146.3"}}

        def issues(text):
            return item_issues({"text": text, "sources": [1]}, ("text",), sources)

        self.assertEqual(issues("On 30 June 2026 and September 15, 16,86,146 in Q2 FY27"), [])
        for text in ("On 29 June 2026", "On 15 October", "16,86,147", "In FY28"):
            self.assertTrue(issues(text), text)


if __name__ == "__main__":
    unittest.main()
