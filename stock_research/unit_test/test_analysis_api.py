"""API, run service and their tables. Agents are fakes; the database is a temporary schema."""

import tempfile
import threading
import unittest
import uuid
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import psycopg
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from stock_research import analysis_service, api
from stock_research import graph as graph_module
from stock_research.agents.finalize_agent.finalize_agent import current_method
from stock_research.agents.finalize_agent.scoring import CRITERIA, total_score
from stock_research.analysis_service import AnalysisService
from stock_research.config.settings import settings
from stock_research import progress
from stock_research.data_collection.providers.screener import UnknownSymbolError
from stock_research.database import AnalysisStore

POINTS = {"AAA": 40.0, "BBB": 80.0, "CCC": 60.0}


def fake_agent(name):
    return lambda state: {"agent_results": {name: {
        "status": "completed", "summary": {"text": f"{name} of {state['stock_symbol']}"},
        "company_name": f"{state['stock_symbol']} Limited",
    }}}


def fake_finalize(state):
    symbol = state["stock_symbol"]
    points = dict.fromkeys(CRITERIA, POINTS.get(symbol)) if symbol in POINTS else {}
    return {
        "research_status": "completed",
        "final_report": {"status": "completed", "method": current_method(),
                         "score": total_score(points), "summary": {"overview": symbol}},
    }


class ApiTest(unittest.TestCase):
    def setUp(self):
        if not settings.DATABASE_URL:
            self.skipTest("DATABASE_URL is not configured")
        schema = f"test_{uuid.uuid4().hex}"
        try:
            self._execute(f"CREATE SCHEMA {schema}")
        except psycopg.OperationalError as exc:
            self.skipTest(f"Database is not reachable: {exc}")
        self.addCleanup(self._execute, f"DROP SCHEMA {schema} CASCADE")
        self.store = AnalysisStore(psycopg.conninfo.make_conninfo(
            settings.DATABASE_URL, options=f"-c search_path={schema}"
        ))
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.patches = self.enterContext(ExitStack())
        self.use(patch.dict(graph_module.AGENT_NODES, {
            name: fake_agent(name) for name in graph_module.AGENT_NODES
        }))
        self.use(patch.object(graph_module, "growth_potential_agent",
                              fake_agent("growth_potential")))
        self.use(patch.object(graph_module, "finalize_agent", fake_finalize))
        self.use(patch.object(graph_module, "report_node", self.fake_report))
        self.use(patch.object(api, "default_analysis_store", lambda: self.store))
        self.use(patch.object(api.observability, "tracing_enabled", lambda: False))
        self.use(patch.object(analysis_service, "find_isin", self.find_isin))
        self.use(patch.object(analysis_service.FinancialMetricDataProvider, "find_workbook",
                              lambda provider, symbol: self.find_workbook(symbol)))

    def use(self, patcher):
        return self.patches.enter_context(patcher)

    @staticmethod
    def _execute(statement):
        with psycopg.connect(settings.DATABASE_URL, connect_timeout=5) as connection:
            connection.execute(statement)

    @staticmethod
    def find_isin(symbol):
        if symbol == "TYPO":
            raise UnknownSymbolError("not on the NSE")
        return f"ISIN-{symbol}"

    @staticmethod
    def find_workbook(symbol):
        if symbol == "NOFILE":
            raise FileNotFoundError("No workbook")
        return f"ISIN-{symbol}"

    def fake_report(self, state):
        path = self.folder / f"{state['run_id']}.pdf"
        path.write_bytes(b"%PDF " + state["stock_symbol"].encode())
        return {"report_files": {"pdf": str(path)}}

    def analyse(self, client, *symbols):
        """Start an analysis and wait for it; closing the service waits for its threads."""
        response = client.post("/analyses", json={"symbols": symbols})
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    def finish(self, client):
        service = client.app.state.service
        service.close()
        client.app.state.service = AnalysisService(self.store)

    def test_three_stocks_run_at_the_same_time(self):
        # Each news agent waits for the other two. One after the other would time out.
        barrier = threading.Barrier(3, timeout=20)

        def waiting_agent(state):
            barrier.wait()
            return fake_agent("news")(state)

        self.use(patch.dict(graph_module.AGENT_NODES, {"news": waiting_agent}))
        with TestClient(api.app) as client:
            body = self.analyse(client, "aaa", "BBB", "CCC", "AAA")
            self.assertEqual([run["symbol"] for run in body["runs"]], ["AAA", "BBB", "CCC"])
            self.finish(client)
            runs = client.get("/runs", params={"batch_id": body["batch_id"]}).json()
            self.assertEqual([run["status"] for run in runs], ["completed"] * 3)
            for run in runs:
                detail = client.get(f"/runs/{run['run_id']}").json()
                self.assertEqual(len(detail["agents"]), 7)
                # No result of another stock
                self.assertTrue(all(
                    agent["summary"]["text"].endswith(run["symbol"])
                    for agent in detail["agents"] if agent["agent"] not in (
                        "finalize", "management_governance")
                ))

    def test_stored_data_report_and_history(self):
        with TestClient(api.app) as client:
            run_id = self.analyse(client, "AAA")["runs"][0]["run_id"]
            self.finish(client)
            run = client.get(f"/runs/{run_id}").json()
            self.assertEqual((run["company_name"], run["total_score"]), ("AAA Limited", 40.0))
            self.assertIsNone(run["report_html_url"])
            result = client.get(f"/runs/{run_id}/agents/financial").json()
            self.assertEqual(result["output"]["summary"], {"text": "financial of AAA"})
            self.assertLessEqual(result["started_at"], result["finished_at"])
            report = client.get(run["report_pdf_url"])
            self.assertEqual((report.content, report.headers["content-type"]),
                             (b"%PDF AAA", "application/pdf"))
            self.analyse(client, "AAA")
            self.finish(client)
            self.assertEqual(len(client.get("/runs", params={"symbol": "aaa"}).json()), 2)
            for path in ("/runs/x", "/runs/x/report", f"/runs/{run_id}/agents/x",
                         f"/runs/{run_id}/report?format=html"):
                self.assertEqual(client.get(path).status_code, 404, path)

    def test_ranking_uses_the_newest_score_of_each_stock(self):
        with TestClient(api.app) as client:
            self.analyse(client, "AAA", "BBB", "CCC", "DDD")  # DDD has no data
            self.finish(client)
            with patch.dict(POINTS, {"AAA": 90.0}):
                self.analyse(client, "AAA")
                self.finish(client)
            stocks = client.get("/ranking").json()["stocks"]
            self.assertEqual([(s["rank"], s["symbol"], s["total_score"]) for s in stocks],
                             [(1, "AAA", 90.0), (2, "BBB", 80.0), (3, "CCC", 60.0),
                              (None, "DDD", 50.0)])
            other = client.get("/ranking", params={"method": "other"}).json()
            self.assertEqual(other["stocks"], [])

    def test_the_same_stock_is_not_analysed_twice_at_once(self):
        release = threading.Event()

        def slow_agent(state):
            release.wait(20)
            return fake_agent("news")(state)

        self.use(patch.dict(graph_module.AGENT_NODES, {"news": slow_agent}))
        with TestClient(api.app) as client:
            try:
                first = self.analyse(client, "AAA")["runs"][0]
                second = self.analyse(client, "AAA")["runs"][0]
            finally:
                release.set()
            self.assertEqual((first["run_id"], first["already_active"]),
                             (second["run_id"], False))
            self.assertTrue(second["already_active"])

    def test_invalid_requests_start_nothing(self):
        with TestClient(api.app) as client:
            response = client.post("/analyses", json={"symbols": ["AAA", "NOFILE"]})
            self.assertEqual(response.status_code, 422)
            self.assertEqual(list(response.json()["detail"]["problems"]), ["NOFILE"])
            for symbols in ([], ["../x"], ["A B"], ["A"] * 21):
                response = client.post("/analyses", json={"symbols": symbols})
                self.assertEqual(response.status_code, 422, symbols)
            self.assertEqual(client.get("/runs").json(), [])

    def test_unknown_symbols_and_missing_files_start_nothing(self):
        with TestClient(api.app) as client:
            response = client.post("/analyses", json={"symbols": ["AAA", "TYPO", "NOFILE"]})
            problems = response.json()["detail"]["problems"]
            self.assertEqual(problems["TYPO"], "not on the NSE")
            self.assertIn("no Screener file for NOFILE", problems["NOFILE"])
            self.assertEqual(client.get("/runs").json(), [])

    def test_live_steps_of_every_agent(self):
        def working_agent(state):
            progress.step("Reading the figures", phase="reading")
            FakeListChatModel(responses=["ok"]).invoke("Say ok")
            return fake_agent("valuation")(state)

        self.use(patch.dict(graph_module.AGENT_NODES, {"valuation": working_agent}))
        with TestClient(api.app) as client:
            run_id = self.analyse(client, "aaa.NS")["runs"][0]["run_id"]
            self.finish(client)
            events = client.get(f"/runs/{run_id}/events").json()
            valuation = [(e["kind"], e["message"]) for e in events if e["agent"] == "valuation"]
            self.assertEqual([kind for kind, _ in valuation], ["start", "step", "ai", "ai", "done"])
            self.assertEqual(valuation[1][1], "Reading the figures")
            self.assertTrue(valuation[3][1].startswith("Answer from"))
            details = [e["detail"] for e in events if e["agent"] == "valuation"]
            self.assertEqual((details[0], details[1]), (None, {"phase": "reading"}))
            # Both ends of the AI call carry the same id, and the answer its duration.
            self.assertEqual(details[2]["call"], details[3]["call"])
            self.assertIn("seconds", details[3])
            agents = {e["agent"] for e in events if e["kind"] == "done"}
            self.assertEqual(agents, {*graph_module.AGENT_NODES, "growth_potential", "finalize",
                                      "report"})
            later = client.get(f"/runs/{run_id}/events", params={"after": events[-3]["id"]})
            self.assertEqual(later.json(), events[-2:])
            self.assertEqual(client.get("/runs/nothing/events").status_code, 404)

    def test_crashing_agent_is_stored_and_the_others_continue(self):
        def crash(state):
            raise KeyError("broken")

        self.use(patch.dict(graph_module.AGENT_NODES, {"valuation": crash}))
        with TestClient(api.app) as client:
            run_id = self.analyse(client, "AAA")["runs"][0]["run_id"]
            self.finish(client)
            agents = {a["agent"]: a for a in client.get(f"/runs/{run_id}").json()["agents"]}
            self.assertEqual(len(agents), 7)
            self.assertEqual(agents["valuation"]["status"], "error")
            self.assertIn("broken", agents["valuation"]["error"])

    def test_failed_graph_and_failed_saving(self):
        with TestClient(api.app) as client:
            with patch.object(self.store, "save_score", side_effect=OSError("down")):
                run_id = self.analyse(client, "AAA")["runs"][0]["run_id"]
                self.finish(client)
            run = client.get(f"/runs/{run_id}").json()
            self.assertEqual(run["status"], "partial")
            self.assertIn("down", run["errors"][0])
            with patch.object(client.app.state.service.graph, "invoke",
                              side_effect=RuntimeError("no graph")):
                run_id = self.analyse(client, "AAA")["runs"][0]["run_id"]
                self.finish(client)
            run = client.get(f"/runs/{run_id}").json()
            self.assertEqual((run["status"], run["errors"]), ("failed", ["RuntimeError: no graph"]))

    def test_restart_closes_interrupted_runs(self):
        self.store.create_tables()
        run, created = self.store.create_run("r1", str(uuid.uuid4()), "AAA", None, "2026-12-19")
        self.assertTrue(created)
        with TestClient(api.app) as client:
            self.assertEqual(client.get("/runs/r1").json()["status"], "failed")
            self.assertFalse(self.analyse(client, "AAA")["runs"][0]["already_active"])


if __name__ == "__main__":
    unittest.main()
