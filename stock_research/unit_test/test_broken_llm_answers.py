import unittest

from langchain_core.messages import AIMessage

from stock_research.agents.util.llm_config import extract_json_object
from stock_research.agents.util.source_checks import find_wrong_statements

SOURCES = [{"id": "A", "date": None, "headline": "h", "content": "c"}]
STATEMENTS = [{"text": "t", "sources": ["A"]}]
EMPTY = AIMessage(content="", response_metadata={"finish_reason": "length"})
GOOD = AIMessage(content='{"statements": [{"id": 1, "verdict": "wrong", "correction": "x"}]}')


class Model:
    def __init__(self, *answers):
        self.answers = list(answers)

    def invoke(self, messages):
        return self.answers.pop(0)


class BrokenAnswerTest(unittest.TestCase):
    def test_answer_at_the_token_limit_is_named(self):
        with self.assertRaisesRegex(ValueError, "token limit"):
            extract_json_object(EMPTY)

    def test_fact_check_is_repeated_once(self):
        self.assertEqual(find_wrong_statements(STATEMENTS, SOURCES, Model(EMPTY, GOOD)), {0: "x"})
        with self.assertRaisesRegex(ValueError, "token limit"):
            find_wrong_statements(STATEMENTS, SOURCES, Model(EMPTY, EMPTY, GOOD))


if __name__ == "__main__":
    unittest.main()
