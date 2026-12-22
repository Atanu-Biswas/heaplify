"""Database tests. They use a temporary schema, never the real tables."""

import unittest
import uuid
from datetime import date, datetime, timezone
from unittest import mock

import psycopg

from stock_research.agents.managment_governance_agent import (
    management_governance_agent as agent_module,
)
from stock_research.config.settings import settings
from stock_research.database import Filing, SourceStore, fingerprint, sync_filings
from stock_research.state import create_initial_state

SOURCE = "nse/corporate_governance"


def filing(text, day=1, key="2026-09-30"):
    return Filing(
        key=key,
        metadata={"text": text},
        fingerprint=fingerprint(text),
        record_date=date.fromisoformat(key),
        published_at=datetime(2026, 10, day, tzinfo=timezone.utc),
    )


class DatabaseTestCase(unittest.TestCase):
    def setUp(self):
        if not settings.DATABASE_URL:
            self.skipTest("DATABASE_URL is not configured")
        self.schema = f"test_{uuid.uuid4().hex}"
        try:
            self._execute(f"CREATE SCHEMA {self.schema}")
        except psycopg.OperationalError as exc:
            self.skipTest(f"Database is not reachable: {exc}")
        self.addCleanup(self._execute, f"DROP SCHEMA {self.schema} CASCADE")
        self.store = SourceStore(
            psycopg.conninfo.make_conninfo(
                settings.DATABASE_URL, options=f"-c search_path={self.schema}"
            )
        )
        self.store.create_tables()
        self.processed = []

    @staticmethod
    def _execute(statement):
        with psycopg.connect(settings.DATABASE_URL, connect_timeout=5) as connection:
            connection.execute(statement)

    def sync(self, filings, status="completed", incomplete=False, store="default"):
        def process(index):
            text = filings[index].metadata["text"]
            self.processed.append(text)
            return {
                "incomplete": incomplete,
                "text": text,
                "llm_summary": {
                    "status": status,
                    "summary": f"Summary of {text}",
                    "reason": "LLM down",
                },
            }

        return sync_filings(
            self.store if store == "default" else store, SOURCE, "TCS", filings, process
        )

    def versions(self):
        with self.store._connect() as connection:
            return [
                (row["version"], row["is_current"], row["metadata"]["text"])
                for row in connection.execute(
                    "SELECT * FROM source_records ORDER BY record_key, version"
                )
            ]


class SyncTests(DatabaseTestCase):
    def test_unchanged_filing_is_not_processed_again(self):
        first, stats = self.sync([filing("a")])
        self.assertEqual((stats["new"], stats["unchanged"]), (1, 0))
        second, stats = self.sync([filing("a")])
        self.assertEqual((stats["new"], stats["unchanged"]), (0, 1))
        self.assertEqual(self.processed, ["a"])
        self.assertEqual(first, second)

    def test_changed_filing_expires_the_old_version(self):
        self.sync([filing("a", day=1)])
        _, stats = self.sync([filing("b", day=2)])
        self.assertEqual(stats["updated"], 1)
        self.assertEqual(self.versions(), [(1, False, "a"), (2, True, "b")])
        [current] = self.store.current_records(SOURCE, "TCS")
        self.assertEqual(current["summary"], "Summary of b")

    def test_original_and_revision_listed_together(self):
        # NSE lists the newest first; output order must stay the same.
        listed = [filing("revision", day=9), filing("original", day=1)]
        for _ in range(2):
            outputs, _ = self.sync(listed)
            self.assertEqual([o["text"] for o in outputs], ["revision", "original"])
        self.assertEqual(
            self.versions(), [(1, False, "original"), (2, True, "revision")]
        )
        self.assertEqual(self.processed, ["original", "revision"])
        # A run that only sees the original must not bring it back.
        self.sync([filing("original", day=1)])
        self.assertEqual(self.store.current_records(SOURCE, "TCS")[0]["version"], 2)

    def test_older_filing_found_later_does_not_become_current(self):
        self.sync([filing("revision", day=9)])
        self.sync([filing("original", day=1)])
        self.assertEqual(
            self.versions(), [(1, True, "revision"), (2, False, "original")]
        )

    def test_failed_summary_keeps_stored_data_and_is_retried(self):
        self.sync([filing("a")])
        _, stats = self.sync([filing("b", day=2)], status="error")
        self.assertEqual(stats["errors"], [{"key": "2026-09-30", "error": "LLM down"}])
        self.assertEqual(self.versions(), [(1, True, "a")])
        self.sync([filing("b", day=2)])
        self.assertEqual(self.versions(), [(1, False, "a"), (2, True, "b")])

    def test_filing_with_nothing_to_summarize_is_left_out(self):
        filings = [filing("empty", day=2)]
        for store in (self.store, None):
            outputs, _ = sync_filings(store, SOURCE, "TCS", filings, lambda index: None)
            self.assertEqual(outputs, [])
        self.assertEqual(self.versions(), [])

    def test_incomplete_filing_is_retried_until_complete(self):
        for _ in range(2):
            self.sync([filing("a")], incomplete=True)
        self.assertEqual(self.versions(), [(1, True, "a")])
        self.sync([filing("a")])
        self.sync([filing("a")])
        self.assertEqual(self.versions(), [(1, False, "a"), (2, True, "a")])
        self.assertEqual(len(self.processed), 3)

    def test_crash_is_logged_and_earlier_filings_are_kept(self):
        def process(index):
            if index == 0:
                raise RuntimeError("boom")
            return {"llm_summary": {"status": "completed", "summary": "ok\x00"}}

        with self.assertRaises(RuntimeError):
            sync_filings(
                self.store, SOURCE, "TCS",
                [filing("new", day=5, key="2026-09-30"),
                 filing("old", day=1, key="2026-06-30")],
                process,
            )
        self.assertEqual(self.versions(), [(1, True, "old")])
        with self.store._connect() as connection:
            run = connection.execute("SELECT * FROM source_runs").fetchone()
        self.assertEqual((run["status"], run["new_count"]), ("failed", 1))

    def test_without_store_everything_is_processed(self):
        _, stats = self.sync([filing("a")], store=None)
        self.assertIsNone(stats)
        self.assertEqual(self.versions(), [])


class AgentTests(DatabaseTestCase):
    def run_agent(self, refresh, handlers):
        with (
            mock.patch.object(settings, "MANAGMENT_AND_GOVERNANCE_REFRESH", refresh),
            mock.patch.object(agent_module, "default_store", lambda: self.store),
            mock.patch.object(agent_module, "SOURCE_HANDLERS", handlers),
        ):
            state = agent_module.management_governance_agent(create_initial_state("tcs"))
        return state["agent_results"]["management_governance"]

    def handlers(self, **broken):
        test = self

        def make(code):
            class Handler:
                def handle(self, symbol, from_date, to_date):
                    if code in broken.get("fail", ()):
                        raise RuntimeError("NSE is down")
                    rows, sync = sync_filings(
                        test.store, code, symbol, [filing("a")],
                        lambda index: {"llm_summary": {
                            "status": "completed", "summary": f"From {code}"}},
                    )
                    return {"rows": rows, "sync": sync}
            return Handler

        return {code: make(code) for code in agent_module.MANAGEMENT_GOVERNANCE_SOURCES}

    def test_database_mode_never_runs_the_tools(self):
        everything_fails = self.handlers(fail=agent_module.MANAGEMENT_GOVERNANCE_SOURCES)
        result = self.run_agent(False, everything_fails)
        self.assertEqual(result["status"], "error")
        self.assertIn("No stored data", result["error"])

        self.assertEqual(self.run_agent(True, self.handlers())["status"], "completed")
        result = self.run_agent(False, everything_fails)
        self.assertEqual((result["status"], result["mode"]), ("completed", "database"))
        self.assertEqual(
            result["sources"][SOURCE]["records"][0]["summary"], f"From {SOURCE}"
        )

    def test_failed_refresh_still_returns_stored_data(self):
        self.run_agent(True, self.handlers())
        result = self.run_agent(True, self.handlers(fail=[SOURCE]))
        self.assertEqual(result["status"], "partial")
        source = result["sources"][SOURCE]
        self.assertEqual(source["refresh"]["error"], "NSE is down")
        self.assertEqual(len(source["records"]), 1)


if __name__ == "__main__":
    unittest.main()
