import unittest
from unittest.mock import patch

from stock_research import observability


class ObservabilityTest(unittest.TestCase):
    def test_off_without_keys(self):
        with (
            patch.object(observability.settings, "LANGFUSE_PUBLIC_KEY", None),
            observability.trace_run("run", "ABC", "batch") as trace,
        ):
            self.assertEqual((trace.trace_id, trace.callbacks, trace.url()), (None, [], None))

    def test_problem_with_langfuse_does_not_stop_the_analysis(self):
        with (
            patch.object(observability, "tracing_enabled", lambda: True),
            patch("langfuse.get_client", side_effect=RuntimeError("bad key")),
            observability.trace_run("run", "ABC", "batch") as trace,
        ):
            self.assertEqual(trace.callbacks, [])


if __name__ == "__main__":
    unittest.main()
