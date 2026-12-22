"""The fictional company of the demo: its figures, the findings of the agents, and the AI answers.

Nothing here comes from a real company. All ratios are calculated from the figures below.
"""

from __future__ import annotations

import copy
import json
from typing import Any

from langchain_core.messages import AIMessage

SYMBOL = "DEMOAPP"
NAME = "Demo Appliances Ltd (fictional)"
DAY = "2026-12-19"

# Crore rupees, financial years 2022 to 2026
YEARS = [f"FY{year}" for year in range(2022, 2027)]
REVENUE = [3120, 3540, 3980, 4420, 5010]
EBITDA = [405, 442, 517, 592, 691]
DEPRECIATION = [110, 120, 130, 140, 152]
PROFIT = [218, 231, 281, 331, 398]
FINANCE_COST = [52, 55, 51, 45, 38]
EQUITY = [1610, 1785, 2005, 2260, 2570]
DEBT = [620, 610, 560, 480, 390]
CASH_FLOW = [240, 190, 350, 390, 505]
CAPEX = [160, 210, 180, 240, 260]
CASH, CURRENT_ASSETS, CURRENT_LIABILITIES, INVENTORY = 310, 2140, 1290, 860
SHARES, PRICE = 12.5, 1180  # Crore shares, rupees
AVERAGE_PE, PEER_PE = 31.5, 40.2
TARGETS = {"Broker A": 1310, "Broker B": 1250, "Broker C": 1420}
EXPECTED_GROWTH = {"Broker A": 17, "Broker B": 15}
HEALTH = 74


def by_year(values: list[float]) -> dict[str, float]:
    return dict(zip(YEARS, values))


def shares_of(values: list[float], total: list[float]) -> list[float]:
    return [round(a / b * 100, 2) for a, b in zip(values, total)]


EBIT = [a - b for a, b in zip(EBITDA, DEPRECIATION)]
GROWTH = [round((b / a - 1) * 100, 2) for a, b in zip(REVENUE, REVENUE[1:])]
CAGR = round(((REVENUE[-1] / REVENUE[1]) ** (1 / 3) - 1) * 100, 2)
EBITDA_MARGIN = shares_of(EBITDA, REVENUE)
MARGIN = shares_of(PROFIT, REVENUE)
ROCE = shares_of(EBIT, [a + b for a, b in zip(EQUITY, DEBT)])
LEVERAGE = [round(a / b, 2) for a, b in zip(DEBT, EQUITY)]
COVER = [round(a / b, 2) for a, b in zip(EBIT, FINANCE_COST)]
FREE_CASH = [a - b for a, b in zip(CASH_FLOW, CAPEX)]
CURRENT_RATIO = round(CURRENT_ASSETS / CURRENT_LIABILITIES, 2)
QUICK_RATIO = round((CURRENT_ASSETS - INVENTORY) / CURRENT_LIABILITIES, 2)
EPS = round(PROFIT[-1] / SHARES, 2)
PE = round(PRICE / EPS, 2)
MARKET_CAP = round(PRICE * SHARES)
EV_EBITDA = round((MARKET_CAP + DEBT[-1] - CASH) / EBITDA[-1], 2)


def item(text: str, *sources: str) -> dict[str, Any]:
    return {"text": text, "sources": list(sources)}


AGENTS: dict[str, dict[str, Any]] = {
    "financial": {
        "status": "completed",
        "summary": {
            "overall_assessment": f"Revenue grew every year, from ₹{REVENUE[0]:,} crore in FY2022 to ₹{REVENUE[-1]:,} crore in FY2026, and margins rose since FY2023.",
            "unit": "crore rupees, consolidated",
            "revenue": by_year(REVENUE),
            "revenue_growth_percent": dict(zip(YEARS[1:], GROWTH)),
            "revenue_cagr_3y_percent": CAGR,
            "ebitda_margin_percent": by_year(EBITDA_MARGIN),
            "net_profit": by_year(PROFIT),
            "net_profit_margin_percent": by_year(MARGIN),
            "roce_percent": by_year(ROCE),
            "key_concerns": [f"The net margin fell to {MARGIN[1]}% in FY2023, when copper and steel became more expensive."],
            "data_confidence": "high",
        },
    },
    "financial_health": {
        "status": "completed",
        "summary": {
            "financial_health_score": HEALTH,
            "overall_assessment": "Debt is falling and interest is well covered. Stock on hand ties up much of the working capital.",
            "total_debt": by_year(DEBT),
            "debt_to_equity": by_year(LEVERAGE),
            "interest_cover": by_year(COVER),
            "operating_cash_flow": by_year(CASH_FLOW),
            "free_cash_flow": by_year(FREE_CASH),
            "current_ratio": {"FY2026": CURRENT_RATIO},
            "quick_ratio": {"FY2026": QUICK_RATIO},
            "inventory": {"FY2026": INVENTORY},
            "data_confidence": "high",
        },
    },
    "valuation": {
        "status": "completed",
        "summary": {
            "overall_assessment": "The share costs more than its own five-year average, but less than the average of its peers.",
            "price": PRICE, "market_cap": MARKET_CAP, "eps_FY2026": EPS,
            "price_to_earnings": PE,
            "price_to_earnings_5y_average": AVERAGE_PE,
            "price_to_earnings_peer_average": PEER_PE,
            "ev_to_ebitda": EV_EBITDA,
            "data_confidence": "medium",
        },
    },
    "management_governance": {
        "status": "completed",
        "sources": {
            "nse/corporate_governance": {"status": "completed", "records": [{"summary": "Half-year to 30 September 2026. The board has 10 directors, 6 of them independent. The chair is not an executive. All committees meet the rules. One penalty of ₹2 lakh for a late filing was paid on 14 August 2026."}]},
            "nse/shareholding_pattern": {"status": "completed", "records": [{"summary": "Quarter to 30 September 2026. Promoters hold 54.2%, unchanged, and no share is pledged. Institutions hold 23.6%, up 0.4 percentage points from the previous quarter."}]},
            "nse/related_party_transactions": {"status": "completed", "records": [{"summary": "Half-year to 30 September 2026. Transactions with related parties were ₹412 crore, counting sales and purchases together. 88% of this amount was with the company's own subsidiaries. No loans were given to promoters."}]},
            "nse/business_responsibility_and_sustainability": {"status": "completed", "records": [{"summary": "FY2026. Energy use per rupee of revenue fell 6.1%. Water use rose 3.4%. There were no deaths at work. 41% of electricity came from renewable sources."}]},
        },
    },
    "news": {
        "status": "completed",
        "company_name": NAME,
        "articles_found": 14,
        "articles": [],
        "summary": {
            "overall_sentiment": "positive",
            "key_events": [
                item("2026-12-08: The company started production at its second air-conditioner plant, with a capacity of 600,000 units a year.", "N1"),
                item("2026-10-28: Revenue in Q2 FY27 rose 14.6% from a year earlier.", "N2"),
                item("2026-09-15: The company recalled 12,000 ceiling fans because of a faulty part. It put the cost at ₹9 crore.", "N3"),
            ],
        },
    },
    "growth_potential": {
        "status": "completed",
        "research": {"rounds": 2, "stop_reason": "nothing important missing", "searched": [
            {"round": 1, "topic": "results", "question": "How fast did the company grow in the latest quarter?"},
            {"round": 1, "topic": "industry", "question": "How large is the market, and who are the main competitors?"},
            {"round": 1, "topic": "expansion", "question": "Which new plants and products are planned?"},
            {"round": 1, "topic": "analysts", "question": "What do brokers expect for earnings and the share price?"},
            {"round": 1, "topic": "risks", "question": "What could slow growth down?"},
            {"round": 2, "topic": "expansion", "question": "How much of the new plant is already under contract?"},
            {"round": 2, "topic": "demand", "question": "How much of sales depends on the summer season?"},
        ]},
        "summary": {
            "growth_potential": "good",
            "current_growth": ["Revenue in Q2 FY27 rose 14.6% from a year earlier. Sales volume rose 11.2%, the rest came from higher prices."],
            "market": ["The company is number two in fans in India with a share of 21%, up from 19% two years ago. Competitor A leads with 26%.",
                       "Fans bring 46% of revenue, kitchen appliances 31% and air conditioners 23%."],
            "growth_drivers": ["The second air-conditioner plant adds 600,000 units a year. 40% of this capacity is under contract with two brands.",
                               "The company plans 150 new service centres by March 2028."],
            "growth_risks": ["About 38% of yearly sales fall in the months from March to June, so a cool summer hurts.",
                             "Copper and steel are about half of material costs."],
            "analyst_views": [f"{name}: target price ₹{target:,}" + (f", expects earnings growth of {EXPECTED_GROWTH[name]}% a year" if name in EXPECTED_GROWTH else "") for name, target in TARGETS.items()],
            "confidence": "medium",
        },
        "sources": [],
    },
}

# Five gradings of every criterion. The figures are copied, the levels are judgements.
FIGURES = {
    "revenue_growth": ({"growth_percent": CAGR}, f"Revenue grew {CAGR}% a year over three years.", ["financial"]),
    "return_on_capital": ({"return_percent": ROCE[-1]}, f"The return on capital employed was {ROCE[-1]}% in FY2026.", ["financial"]),
    "expected_earnings_growth": ({"growth_percent": list(EXPECTED_GROWTH.values())}, "Two brokers expect earnings to grow 15% and 17% a year.", ["growth_potential"]),
    "multiple_vs_history": ({"current_multiple": PE, "historical_multiple": AVERAGE_PE}, f"The P/E is {PE}, against a five-year average of {AVERAGE_PE}.", ["valuation"]),
    "multiple_vs_peers": ({"current_multiple": PE, "peer_multiple": PEER_PE}, f"The P/E is {PE}, against {PEER_PE} for its peers.", ["valuation"]),
    "price_for_growth": ({"price_to_earnings": PE, "growth_percent": list(EXPECTED_GROWTH.values())}, f"A P/E of {PE} stands against expected growth of 15% to 17%.", ["valuation", "growth_potential"]),
    "analyst_upside": ({"current_price": PRICE, "target_prices": list(TARGETS.values())}, f"Three target prices lie between ₹1,250 and ₹1,420, at a price of ₹{PRICE:,}.", ["valuation", "growth_potential"]),
}
LEVELS = {
    "profit_trend": ([5, 5, 5, 5, 5], "Net profit and its margin rose in each of the last three years.", ["financial"]),
    "market_position": ([4, 4, 4, 5, 4], "Number two in fans with a share of 21%, up from 19%.", ["growth_potential"]),
    "pricing_power": ([4, 3, 4, 4, 3], f"The net margin recovered from {MARGIN[1]}% to {MARGIN[-1]}% although material costs rose.", ["financial"]),
    "diversification": ([4, 4, 4, 4, 4], "Fans bring 46% of revenue; kitchen appliances and air conditioners contribute clearly.", ["growth_potential"]),
    "earnings_stability": ([3, 3, 4, 3, 3], "Profit never fell, but 38% of sales depend on four summer months.", ["growth_potential"]),
    "current_growth": ([4, 4, 3, 4, 4], "Revenue rose 14.6% in Q2 FY27, of which 11.2% came from volume.", ["growth_potential"]),
    "growth_drivers": ([4, 4, 4, 4, 4], "The new plant is running and 40% of its capacity is under contract.", ["growth_potential"]),
    "growth_risks": ([3, 3, 3, 2, 3], "Weather and metal prices can hurt, but the company adds products that sell all year.", ["growth_potential"]),
    "board_and_compliance": ([4, 4, 4, 4, 4], "6 of 10 directors are independent; there was one small penalty.", ["management_governance"]),
    "ownership": ([4, 4, 5, 4, 4], "Promoters hold 54.2% without a pledge; institutions added 0.4 percentage points.", ["management_governance"]),
    "related_parties": ([4, 4, 4, 4, 4], "88% of the transactions were with own subsidiaries.", ["management_governance"]),
    "sustainability": ([3, 3, 4, 3, 3], "Energy use fell 6.1%, water use rose 3.4%, and nobody died at work.", ["management_governance"]),
}


def grading(number: int) -> dict[str, Any]:
    return {"scores": {
        **{name: {"assessable": True, "values": values, "evidence": text, "sources": sources}
           for name, (values, text, sources) in FIGURES.items()},
        **{name: {"assessable": True, "level": levels[number], "evidence": text, "sources": sources}
           for name, (levels, text, sources) in LEVELS.items()},
    }}


# Three mistakes are planted in the first draft: a wrong number, a word that only makes sense
# inside the system, and a correct number with a wrong meaning.
WRONG_NUMBER = item(f"Revenue rose from ₹{REVENUE[0]:,} crore in FY2022 to ₹5,310 crore in FY2026.", "financial")
INTERNAL_WORD = item(f"Data confidence is high, and the return on capital employed reached {ROCE[-1]}% in FY2026.", "financial")
WRONG_MEANING = item("88% of the company's sales went to its own subsidiaries in the half-year to 30 September 2026.", "management_governance")
CORRECTED = {
    WRONG_NUMBER["text"]: item(f"Revenue rose from ₹{REVENUE[0]:,} crore in FY2022 to ₹{REVENUE[-1]:,} crore in FY2026.", "financial"),
    INTERNAL_WORD["text"]: item(f"The return on capital employed, which shows how well the company uses its money, reached {ROCE[-1]}% in FY2026.", "financial"),
    WRONG_MEANING["text"]: item("Own subsidiaries made up 88% of all transactions with related parties in the half-year to 30 September 2026. This counts sales and purchases together.", "management_governance"),
}
CHECK_ANSWER = "The 88% is the share of all related-party transactions, sales and purchases together. It is not a share of the company's sales."

DRAFT = {
    "overview": item(f"Demo Appliances makes fans, kitchen appliances and air conditioners. It is number two in fans in India. Revenue grew {CAGR}% a year over the last three years, and the net margin reached {MARGIN[-1]}% in FY2026. Debt is falling while the company builds new capacity. The share is more expensive than its own average of the past five years. Much depends on whether the new air-conditioner plant fills up, and on the weather in summer.", "financial", "financial_health", "valuation", "growth_potential"),
    "strengths": [
        item(f"Net profit rose every year, from ₹{PROFIT[0]} crore in FY2022 to ₹{PROFIT[-1]} crore in FY2026.", "financial"),
        item(f"Debt fell to {LEVERAGE[-1]} times equity in FY2026, and operating profit covered interest {COVER[-1]} times.", "financial_health"),
        item("The share of the Indian fan market grew from 19% to 21% in two years.", "growth_potential"),
    ],
    "concerns": [
        item(f"At {PE} times earnings, the share costs more than its five-year average of {AVERAGE_PE}.", "valuation"),
        item("About 38% of yearly sales fall in the months from March to June.", "growth_potential"),
        item("The company recalled 12,000 ceiling fans in September 2026 because of a faulty part.", "news"),
    ],
    "financial_performance": {
        "assessment": item(f"Revenue grew in every year since FY2022. Growth was {GROWTH[-1]}% in FY2026, faster than the {GROWTH[-2]}% of the year before. The EBITDA margin, which is profit before interest, tax and depreciation as a share of revenue, rose from {EBITDA_MARGIN[1]}% in FY2023 to {EBITDA_MARGIN[-1]}% in FY2026.", "financial"),
        "strengths": [WRONG_NUMBER, INTERNAL_WORD],
        "concerns": [item(f"The net margin fell to {MARGIN[1]}% in FY2023, when copper and steel became more expensive.", "financial")],
    },
    "financial_health": {
        "assessment": item(f"Total debt fell from ₹{DEBT[0]} crore in FY2022 to ₹{DEBT[-1]} crore in FY2026. In the same time, the yearly cash flow from operations grew from ₹{CASH_FLOW[0]} crore to ₹{CASH_FLOW[-1]} crore.", "financial_health"),
        "strengths": [item(f"After investments, ₹{FREE_CASH[-1]} crore of cash were left in FY2026.", "financial_health")],
        "concerns": [item(f"Without its stock of goods, short-term assets were only {QUICK_RATIO} times short-term debts in FY2026.", "financial_health")],
    },
    "business": {
        "assessment": item("The company sells household appliances under its own brand. Fans are the largest business. Air conditioners are the smallest, but they get most of the new capacity.", "growth_potential"),
        "segments": [item("Fans brought 46% of revenue, kitchen appliances 31% and air conditioners 23%.", "growth_potential")],
        "competition": [item("Competitor A leads the fan market with 26%. Demo Appliances follows with 21%.", "growth_potential")],
    },
    "growth": {
        "assessment": item("Growth comes mainly from higher sales volume, not only from prices. The new plant can support it for the next years, if the company finds buyers for the part that is not yet under contract.", "growth_potential"),
        "current_growth": [item("Revenue in Q2 FY27 rose 14.6% from a year earlier. Sales volume rose 11.2%.", "growth_potential")],
        "drivers": [
            item("The second air-conditioner plant can make 600,000 units a year, and 40% of this capacity is under contract.", "growth_potential"),
            item("The company plans 150 new service centres by March 2028.", "growth_potential"),
        ],
        "risks": [
            item("A cool summer would hurt, because fans and air conditioners sell mostly in hot months.", "growth_potential"),
            item("Copper and steel are about half of material costs.", "growth_potential"),
        ],
    },
    "valuation": {
        "assessment": item(f"The share costs {PE} times the earnings of FY2026. That is above its own average of {AVERAGE_PE} and below the {PEER_PE} of its peers. Investors already pay for some of the growth that is expected.", "valuation"),
        "points": [item(f"The whole company, including debt, is valued at {EV_EBITDA} times EBITDA.", "valuation")],
        "analyst_views": [item("Three brokers give target prices between ₹1,250 and ₹1,420. Two of them expect earnings to grow 15% and 17% a year.", "growth_potential")],
    },
    "governance": {
        "assessment": item("The board has a majority of independent directors and a chair without an executive role. Ownership was stable in the latest quarter.", "management_governance"),
        "board": [item("6 of the 10 directors are independent. One penalty of ₹2 lakh for a late filing was paid on 14 August 2026.", "management_governance")],
        "ownership": [item("Promoters held 54.2% on 30 September 2026 and had pledged no shares. Institutions held 23.6%, up 0.4 percentage points.", "management_governance")],
        "related_parties": [WRONG_MEANING],
        "sustainability": [item("Energy use per rupee of revenue fell 6.1% in FY2026, while water use rose 3.4%.", "management_governance")],
    },
    "news": {
        "assessment": item("The news of the past months was mostly good. The start of the new plant matters most. The recall was small compared with the profit of the company.", "news", "financial"),
        "events": [
            item("8 December 2026: The company started production at its second air-conditioner plant.", "news"),
            item("28 October 2026: The company reported 14.6% more revenue for Q2 FY27.", "news"),
            item("15 September 2026: It recalled 12,000 ceiling fans and put the cost at ₹9 crore.", "news"),
        ],
    },
    "watch_next": [
        item("How much of the new air-conditioner capacity gets a contract; so far it is 40%.", "growth_potential"),
        item("Sales in the summer months from March to June, which bring about 38% of the year.", "growth_potential"),
        item("Prices of copper and steel, about half of material costs.", "growth_potential"),
    ],
}


class ScriptedModel:
    """Stands in for the AI model, so that the demo costs nothing and is always the same."""

    def __init__(self) -> None:
        self.gradings = iter(range(5))

    def bind(self, **options: Any) -> ScriptedModel:
        return self

    def invoke(self, messages: list[Any]) -> AIMessage:
        request = messages[-1].content
        task, _, payload = request.partition("\n")
        data = json.loads(payload)
        if task.startswith("Grade"):
            answer = grading(next(self.gradings))
        elif task.startswith("Write"):
            answer = copy.deepcopy(DRAFT)
        elif task.startswith("Check"):
            answer = {"statements": [
                {"id": s["id"], "verdict": "wrong", "correction": CHECK_ANSWER}
                for s in data["statements"] if s["text"] == WRONG_MEANING["text"]
            ]}
        elif task.startswith("Correct"):
            answer = {"statements": [
                {"id": s["id"], **CORRECTED[s["text"]]} for s in data["statements"]
            ]}
        else:
            raise ValueError(f"No scripted answer for: {task}")
        return AIMessage(content=json.dumps(answer, ensure_ascii=False))
