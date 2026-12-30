import json
import re
import threading
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage

from stock_research.agents.finalize_agent import finalize_agent as module
from stock_research.agents.finalize_agent.finalize_agent import finalize_agent
from stock_research.agents.finalize_agent.final_summary import (
    LISTS,
    SECTIONS,
    internal_words,
)
from stock_research.agents.finalize_agent.scoring import (
    CRITERIA,
    PILLARS,
    criterion_points,
    method_id,
    total_score,
)

FACTS = "Revenue grew 12% and ROCE was 18%."


def grading(level=3, **changes):
    scores = {}
    for name, criterion in CRITERIA.items():
        basis = (
            {"values": {key: 12 for key in criterion.inputs}} if criterion.formula
            else {"level": level}
        )
        scores[name] = {"assessable": True, **basis, "evidence": "Revenue grew 12%.",
                        "sources": ["financial"]}
    return {"scores": {**scores, **changes}}


def summary(**changes):
    item = {"text": "Revenue grew 12%.", "sources": ["financial"]}
    return {
        "overview": item,
        **{field: [item] for field in LISTS},
        **{
            section: {"assessment": item, **{field: [item] for field in fields}}
            for section, (_, fields) in SECTIONS.items()
        },
        **changes,
    }


class FakeLLM:
    def __init__(self, gradings=None, summaries=None, checks=None, corrections=None):
        self.gradings = list(gradings or [grading()])
        self.summaries = list(summaries or [summary()])
        self.checks = list(checks or [{"statements": []}])
        self.corrections = list(corrections or [{"statements": []}])
        self.lock, self.requests, self.options = threading.Lock(), [], {}

    def bind(self, **options):
        self.options = options
        return self

    def invoke(self, messages):
        skill = messages[0].content[:60]
        with self.lock:
            self.requests.append((skill, messages))
            replies = next(replies for name, replies in (
                ("Fact-Check", self.checks), ("Correction", self.corrections),
                ("Final Scoring", self.gradings), ("Public Report", self.summaries),
            ) if name in skill)
            reply = replies.pop(0) if len(replies) > 1 else replies[0]
        return AIMessage(content=reply if isinstance(reply, str) else json.dumps(reply))


RESULTS = {
    "financial": {"status": "completed", "summary": {"text": FACTS}},
    "financial_health": {"status": "completed", "summary": {"financial_health_score": 80}},
}


def run(llm, results=None):
    with patch.object(module.LLMInstanceFactory, "create_open_router_llm_instance",
                      return_value=llm):
        return finalize_agent({"stock_symbol": "abc", "analysis_date": "2026-12-19",
                               "agent_results": RESULTS if results is None else results})


class ScoringTest(unittest.TestCase):
    def test_weights(self):
        self.assertEqual({key: pillar["weight"] for key, pillar in PILLARS.items()}, {
            "financial_quality": 25, "business_quality": 20, "growth_potential": 15,
            "valuation_attractiveness": 25, "management_governance": 15,
        })
        for pillar in PILLARS.values():
            self.assertEqual(sum(c.weight for c in pillar["criteria"].values()), 100)

    def test_skill_describes_every_criterion(self):
        skill = module._load_skill("final_scoring_skill.md")
        described = set(re.findall(r"^(?:\| |\*\*)`(\w+)`", skill, re.MULTILINE))
        self.assertEqual(described, set(CRITERIA) - {"financial_strength"})

    def test_limits_of_the_total(self):
        for points, rating in ((0, "very weak"), (50, "average"), (100, "very strong")):
            score = total_score(dict.fromkeys(CRITERIA, float(points)))
            self.assertEqual((score["total"], score["rating"]), (points, rating))
            self.assertTrue(score["rankable"])

    def test_missing_criteria_are_neutral_and_lower_the_coverage(self):
        score = total_score({"revenue_growth": 100.0})
        self.assertEqual(score["total"], 52.5)  # 25% x 20% x 50 points above neutral
        self.assertEqual((score["coverage_percent"], score["rankable"]), (5.0, False))

    def test_points_rise_evenly(self):
        def points(value):
            return criterion_points("revenue_growth", {"values": {"growth_percent": value}})

        self.assertEqual([points(v) for v in (-50, 0, 2.5, 10, 25, 90)],
                         [0, 20, 30, 60, 100, 100])

    def test_lower_multiple_is_better_and_losses_are_not_cheap(self):
        def points(current):
            return criterion_points("multiple_vs_history", {
                "values": {"current_multiple": current, "historical_multiple": 20},
            })

        self.assertGreater(points(15), points(20))
        self.assertGreater(points(20), points(25))
        self.assertEqual(points(-1), 0)

    def test_median_of_several_targets(self):
        self.assertAlmostEqual(criterion_points("analyst_upside", {
            "values": {"current_price": 100, "target_prices": [90, 110, 900]},
        }), 50, places=6)

    def test_invalid_verdicts(self):
        for name, verdict in (
            ("growth_risks", {"level": 6}), ("growth_risks", {"level": True}),
            ("growth_risks", {"level": 2.5}), ("revenue_growth", {"level": 3}),
            ("revenue_growth", {"values": {"growth_percent": "12%"}}),
            ("analyst_upside", {"values": {"current_price": 0, "target_prices": [1]}}),
            ("analyst_upside", {"values": {"current_price": 5, "target_prices": []}}),
        ):
            with self.subTest(verdict), self.assertRaises(ValueError):
                criterion_points(name, verdict)

    def test_method_changes_with_everything_that_decides_a_score(self):
        ids = {method_id("a", "m", 5), method_id("b", "m", 5), method_id("a", "n", 5),
               method_id("a", "m", 3)}
        self.assertEqual(len(ids), 4)
        self.assertEqual(method_id("a", "m", 5), method_id("a", "m", 5))


class FinalizeTest(unittest.TestCase):
    def criterion(self, update, name):
        return next(
            pillar["criteria"][name]
            for pillar in update["final_report"]["score"]["pillars"].values()
            if name in pillar["criteria"]
        )

    def test_complete_report(self):
        llm = FakeLLM()
        update = run(llm)
        self.assertEqual(update["research_status"], "completed")
        self.assertEqual(update["final_summary"], "Revenue grew 12%.")
        self.assertEqual(update["errors"], [])
        self.assertEqual(llm.options["temperature"], 0)
        self.assertEqual(update["final_report"]["score"]["runs"], module.SCORING_RUNS)
        self.assertEqual(self.criterion(update, "financial_strength")["points"], 80)

    def test_one_odd_grading_does_not_change_the_score(self):
        usual = run(FakeLLM())["final_report"]["score"]["total"]
        odd = run(FakeLLM([grading(5), grading()]))["final_report"]["score"]
        self.assertEqual(odd["total"], usual)
        self.assertEqual(odd["pillars"]["business_quality"]["criteria"]
                         ["pricing_power"]["spread"], 50)

    def test_figure_that_is_not_in_the_source_is_not_used(self):
        invented = {"assessable": True, "values": {"growth_percent": 45},
                    "evidence": "Revenue grew.", "sources": ["financial"]}
        update = run(FakeLLM([grading(revenue_growth=invented)]))
        self.assertIsNone(self.criterion(update, "revenue_growth")["points"])
        self.assertIn("45", update["final_report"]["scoring_issues"][0])

    def test_not_assessable_criterion(self):
        missing = {"assessable": False, "evidence": "No data", "sources": []}
        update = run(FakeLLM([grading(market_position=missing)]))
        self.assertIsNone(self.criterion(update, "market_position")["points"])
        self.assertEqual(update["final_report"]["score"]["coverage_percent"], 94.0)

    def test_broken_gradings(self):
        self.assertEqual(run(FakeLLM(["no json", grading()]))["research_status"], "completed")
        update = run(FakeLLM(["no json"]))
        self.assertEqual(update["research_status"], "error")
        self.assertNotIn("score", update["final_report"])
        self.assertEqual(len(update["errors"]), 1)

    def test_failed_agent_gives_partial_report(self):
        update = run(FakeLLM(), {**RESULTS, "valuation": {"status": "error"}})
        self.assertEqual(update["research_status"], "partial")
        self.assertEqual(update["final_report"]["failed_agents"], ["valuation"])
        self.assertIn("valuation", update["errors"][0])

    def test_no_findings(self):
        update = run(FakeLLM(), {"financial": {"status": "error"}})
        self.assertEqual(update["research_status"], "error")

    @staticmethod
    def text(value, sources=("financial",)):
        return {"text": value, "sources": list(sources)}

    @staticmethod
    def correction(value, number=1):
        return {"statements": [{"id": number, "text": value, "sources": ["financial"]}]}

    def test_statement_rejected_by_the_fact_check_is_corrected_and_published(self):
        wrong = {"statements": [{"id": 1, "verdict": "wrong", "correction": "It was ROCE"}]}
        llm = FakeLLM(
            summaries=[summary(overview=self.text("Margin was 18%."))],
            checks=[wrong, {"statements": []}], corrections=[self.correction("ROCE was 18%.")],
        )
        update = run(llm)
        self.assertEqual(update["research_status"], "completed")
        self.assertEqual(update["final_summary"], "ROCE was 18%.")
        correction, = update["final_report"]["corrections"]
        self.assertEqual((correction["place"], correction["before"], correction["after"]),
                         ("overview", "Margin was 18%.", "ROCE was 18%."))
        # Only the corrected statement is compared again.
        checks = [m for skill, m in llm.requests if "Fact-Check" in skill]
        self.assertEqual(len(checks), 2)
        self.assertIn("ROCE was 18%.", checks[1][1].content)
        self.assertNotIn('"id": 2', checks[1][1].content)

    def test_invented_number_and_internal_words_are_corrected(self):
        for text in ("Revenue grew 99%.", "The financial agent says revenue grew 12%.",
                     "Revenue grew 12%, with low confidence."):
            with self.subTest(text):
                update = run(FakeLLM(summaries=[summary(overview=self.text(text))],
                                     corrections=[self.correction("Revenue grew 12%.")]))
                self.assertEqual((update["research_status"], update["final_summary"]),
                                 ("completed", "Revenue grew 12%."))

    def test_only_the_bad_sentence_goes_if_it_cannot_be_corrected(self):
        text = "Revenue grew 12%. It will grow 99%. ROCE was 18%."
        update = run(FakeLLM(summaries=[summary(overview=self.text(text))],
                             corrections=[self.correction(text)]))
        self.assertEqual((update["research_status"], update["final_summary"]),
                         ("completed", "Revenue grew 12%. ROCE was 18%."))

    def test_statement_that_stays_wrong_is_not_published(self):
        update = run(FakeLLM(summaries=[summary(overview=self.text("Revenue grew 99%."))],
                             corrections=[self.correction("Revenue grew 99%.")]))
        self.assertEqual((update["research_status"], update["final_summary"]), ("partial", ""))
        self.assertIn("overview", update["errors"][0])
        self.assertIn("score", update["final_report"])

    def test_unsupported_point_is_dropped(self):
        update = run(FakeLLM(
            summaries=[summary(strengths=[self.text("Growth of 99%."), self.text("ROCE was 18%.")])],
            corrections=[self.correction("")],
        ))
        self.assertEqual(update["research_status"], "completed")
        self.assertEqual([item["text"] for item in update["final_report"]["summary"]["strengths"]],
                         ["ROCE was 18%."])

    def test_unchecked_text_is_not_published(self):
        update = run(FakeLLM(checks=["no json"]))
        self.assertEqual((update["research_status"], update["final_summary"]), ("partial", ""))

    def test_broken_answer_is_repaired(self):
        llm = FakeLLM(summaries=['{"overview": ', summary()])
        self.assertEqual(run(llm)["research_status"], "completed")
        second = [m for skill, m in llm.requests if "Public Report" in skill][1]
        self.assertIn("not the required JSON", second[-1].content)

    def test_list_items_as_plain_strings_are_asked_for_again(self):
        plain = summary(strengths=["Revenue grew 12%."], news={"assessment": None,
                                                                "events": ["ROCE was 18%."]})
        llm = FakeLLM(summaries=[plain, summary()])
        update = run(llm)
        self.assertEqual(update["research_status"], "completed")
        self.assertEqual(len(update["final_report"]["summary"]["strengths"]), 1)
        second = [m for skill, m in llm.requests if "Public Report" in skill][1]
        self.assertIn("strengths: item 1", second[-1].content)
        self.assertIn("news.events: item 1", second[-1].content)

    def test_list_items_that_stay_plain_strings_are_reported(self):
        update = run(FakeLLM(summaries=[summary(strengths=["Revenue grew 12%."])]))
        self.assertEqual(update["research_status"], "partial")
        self.assertIn("not in the required form: strengths", update["errors"][0])
        # The rest of the report is still published.
        self.assertEqual(update["final_summary"], "Revenue grew 12%.")
        self.assertEqual(update["final_report"]["summary"]["strengths"], [])
        self.assertEqual(len(update["final_report"]["summary"]["business"]["segments"]), 1)

    def test_internal_words(self):
        for text in ("see growth_potential", "in W12", "a score of 72 out of 100", "data confidence",
                     "the figure is provisional", "net profit is unavailable", "sources; the sources",
                     "this cannot be confirmed"):
            self.assertTrue(internal_words(text), text)
        for text in ("Investors gained confidence.", "A source of growth is retail.",
                     "Jefferies has a Buy rating with a target of ₹1,650.",
                     "It sells chemical agents.", "No shares are pledged."):
            self.assertEqual(internal_words(text), [], text)


if __name__ == "__main__":
    unittest.main()
