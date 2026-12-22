"""The fixed scoring system of the final score. All arithmetic happens here, not in an LLM.

Changing anything here changes the method id of new scores, see `method_id`.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import Any, Callable

Anchors = tuple[tuple[float, float], ...]

NEUTRAL_SCORE = 50.0
# Below this share of assessed criteria the score is mostly neutral filling.
MIN_COVERAGE_PERCENT = 60.0
RATINGS = ((75, "very strong"), (60, "strong"), (45, "average"), (30, "weak"), (0, "very weak"))


@dataclass(frozen=True)
class Criterion:
    """One question of the rubric.

    Without `formula` the LLM gives a level from 1 to 5. With it, the LLM only copies the
    `inputs` from the sources; the formula and the anchors turn them into points.
    """

    weight: int  # Percent of its pillar
    inputs: tuple[str, ...] = ()
    formula: Callable[..., float] | None = None
    anchors: Anchors = ()


def _same(value: float) -> float:
    return value


def _multiple_ratio(current: float, reference: float) -> float:
    # A negative multiple means losses, which is never cheap.
    return current / reference if current > 0 and reference > 0 else float("inf")


def _upside_percent(price: float, target: float) -> float:
    return (target / price - 1) * 100


_MULTIPLE: Anchors = ((0.6, 100), (0.8, 75), (1.0, 50), (1.25, 25), (1.6, 0))

PILLARS: dict[str, dict[str, Any]] = {
    "financial_quality": {"name": "Financial Quality", "weight": 25, "criteria": {
        "revenue_growth": Criterion(
            20, ("growth_percent",), _same,
            ((-5, 0), (0, 20), (5, 40), (10, 60), (15, 80), (25, 100)),
        ),
        "return_on_capital": Criterion(
            30, ("return_percent",), _same, ((0, 0), (8, 30), (15, 60), (20, 80), (30, 100)),
        ),
        "profit_trend": Criterion(20),
        # Taken from the financial health agent by code.
        "financial_strength": Criterion(30, ("health_score",), _same, ((0, 0), (100, 100))),
    }},
    "business_quality": {"name": "Business Quality", "weight": 20, "criteria": {
        "market_position": Criterion(30),
        "pricing_power": Criterion(25),
        "diversification": Criterion(20),
        "earnings_stability": Criterion(25),
    }},
    "growth_potential": {"name": "Growth Potential", "weight": 15, "criteria": {
        "current_growth": Criterion(25),
        "expected_earnings_growth": Criterion(
            25, ("growth_percent",), _same,
            ((-5, 0), (0, 15), (5, 30), (10, 50), (15, 70), (20, 85), (30, 100)),
        ),
        "growth_drivers": Criterion(30),
        "growth_risks": Criterion(20),
    }},
    "valuation_attractiveness": {
        "name": "Valuation Attractiveness", "weight": 25, "criteria": {
            "multiple_vs_history": Criterion(
                30, ("current_multiple", "historical_multiple"), _multiple_ratio, _MULTIPLE
            ),
            "multiple_vs_peers": Criterion(
                20, ("current_multiple", "peer_multiple"), _multiple_ratio, _MULTIPLE
            ),
            "price_for_growth": Criterion(
                25, ("price_to_earnings", "growth_percent"), _multiple_ratio,
                ((0.5, 100), (1.0, 75), (1.5, 50), (2.5, 25), (4.0, 0)),
            ),
            "analyst_upside": Criterion(
                25, ("current_price", "target_prices"), _upside_percent,
                ((-20, 0), (0, 25), (10, 50), (20, 75), (40, 100)),
            ),
        },
    },
    "management_governance": {
        "name": "Management & Governance", "weight": 15, "criteria": {
            "board_and_compliance": Criterion(30),
            "ownership": Criterion(30),
            "related_parties": Criterion(30),
            "sustainability": Criterion(10),
        },
    },
}
CRITERIA: dict[str, Criterion] = {
    name: criterion
    for pillar in PILLARS.values()
    for name, criterion in pillar["criteria"].items()
}


def method_id(skill: str, model: str | None, runs: int) -> str:
    """Id of everything that decides a score. Only scores with the same id are comparable."""
    content = "\n".join([Path(__file__).read_text(encoding="utf-8"), skill, str(model), str(runs)])
    return hashlib.sha256(content.encode()).hexdigest()[:12]


def _interpolate(value: float, anchors: Anchors) -> float:
    """Points between two anchors are in proportion, so there are no jumps at a limit."""
    if value <= anchors[0][0]:
        return float(anchors[0][1])
    for (low, low_points), (high, high_points) in zip(anchors, anchors[1:]):
        if value <= high:
            share = (value - low) / (high - low)
            return low_points + share * (high_points - low_points)
    return float(anchors[-1][1])


def _number(value: Any) -> float:
    """A number, or the median of a list of numbers."""
    values = value if isinstance(value, list) else [value]
    if not values or any(
        isinstance(entry, bool) or not isinstance(entry, (int, float)) for entry in values
    ):
        raise ValueError(f"{value!r} is not a number or a list of numbers")
    return float(median(values))


def criterion_points(name: str, verdict: dict[str, Any]) -> float:
    """Points from 0 to 100 for the level or the figures of one verdict."""
    criterion = CRITERIA[name]
    if criterion.formula is None:
        level = verdict.get("level")
        if isinstance(level, bool) or level not in (1, 2, 3, 4, 5):
            raise ValueError(f"{name} needs a level from 1 to 5")
        return (level - 1) * 25.0
    values = verdict.get("values")
    if not isinstance(values, dict) or any(key not in values for key in criterion.inputs):
        raise ValueError(f"{name} needs the values {', '.join(criterion.inputs)}")
    try:
        result = criterion.formula(*(_number(values[key]) for key in criterion.inputs))
    except ZeroDivisionError as exc:
        raise ValueError(f"{name} has a zero among its values") from exc
    return _interpolate(result, criterion.anchors)


def total_score(points: dict[str, float | None]) -> dict[str, Any]:
    """Weighted score of all criteria. A criterion without points counts as neutral.

    Leaving it out instead would let a stock win with a few good figures and no others.
    """
    pillars, total, assessed = {}, 0.0, 0.0
    for key, pillar in PILLARS.items():
        score = coverage = 0.0
        for name, criterion in pillar["criteria"].items():
            value = points.get(name)
            score += criterion.weight / 100 * (NEUTRAL_SCORE if value is None else value)
            coverage += 0 if value is None else criterion.weight
        total += pillar["weight"] / 100 * score
        assessed += pillar["weight"] / 100 * coverage
        pillars[key] = {
            "name": pillar["name"],
            "weight": pillar["weight"],
            "score": round(score, 1),
            "weighted_points": round(pillar["weight"] / 100 * score, 2),
            "coverage_percent": round(coverage, 1),
        }
    total = round(total, 1)
    return {
        "total": total,
        "rating": next(name for limit, name in RATINGS if total >= limit),
        "coverage_percent": round(assessed, 1),
        "rankable": round(assessed, 1) >= MIN_COVERAGE_PERCENT,
        "pillars": pillars,
    }
