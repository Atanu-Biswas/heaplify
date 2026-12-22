---
name: financial-performance-report
version: 1.0.0
description: Generate an evidence-based historical financial performance report from pre-calculated metrics and historical financial statement data.
---

# Financial Performance Report Skill

## Purpose

Generate a structured, evidence-based Financial Performance Report for a listed company using:
1. Pre-calculated metrics from a deterministic calculation layer.
2. Historical annual and quarterly financial statement data, ideally covering 5–10 years.
3. Source metadata and data-quality information.

The agent interprets the supplied data, identifies trends and anomalies, explains supported conclusions, and writes the report. It must not invent values or silently repair source data.

## Scope

### A. Revenue growth
Assess annual revenue growth; 3Y, 5Y and 10Y CAGR where available; quarterly revenue growth (prefer YoY); revenue consistency; acceleration/deceleration; and acquisition-led growth only when acquisition or segment disclosures are supplied.

Answer:
- Is revenue growing over the long term?
- Is growth consistent or concentrated in a few years?
- Is growth accelerating, slowing, volatile, or declining?
- Do recent quarterly trends support the annual trend?
- Is there evidence of acquisitions, divestments, or business-mix changes?

Use the supplied revenue-consistency definition. If it is percentage of valid annual YoY observations with positive growth:
`positive_growth_years / valid_yoy_observations * 100`
Do not substitute another formula.

### B. Profitability
Assess, when available and validated:
- Net profit, operating profit, EBITDA and EPS growth.
- Gross profit, operating profit, EBITDA and net profit margins.

Answer:
- Is the company becoming more profitable?
- Are margins expanding, stable, or contracting?
- Is profit growing faster or slower than revenue?
- Is there evidence of cost pressure?
- Are reported profits materially affected by other income or exceptional items?
- Is EPS growth consistent with net profit growth?

If revenue increases while net profit repeatedly declines, identify the periods and quantify the divergence. Discuss causes only when supported by supplied data/disclosures. Otherwise describe them as hypotheses requiring investigation.

### C. Return ratios
Assess ROE, ROA and ROCE where available and validated.

Answer:
- Are returns improving, stable, deteriorating, or volatile?
- Is the company generating stronger returns from its asset and capital base?
- Are unusual movements potentially associated with balance-sheet changes, if the supplied data supports that explanation?

For non-financial companies, ROCE is an important capital-efficiency measure. Do not apply generic ROCE interpretation to banks and other financial institutions without an appropriate methodology.

## Expected input

Use the actual field names supplied by the calling system. The following is a conceptual contract, not a mandatory exact schema:

```json
{
  "company": {"name": "Company name", "symbol": "NSE symbol"},
  "metadata": {
    "analysis_date": "YYYY-MM-DD",
    "currency": "INR",
    "unit": "INR_CRORE",
    "reporting_basis": "consolidated | standalone | unknown",
    "sources": []
  },
  "calculated_metrics": {
    "revenue_growth": {},
    "profitability": {},
    "return_ratios": {}
  },
  "historical_data": {"annual": {}, "quarterly": {}},
  "data_quality": {
    "warnings": [],
    "missing_metrics": [],
    "provisional_metrics": [],
    "cross_source_validation": []
  }
}
```

### Provenance rules
- Preserve source, reporting basis, currency, unit and fiscal period.
- Never combine provider values into one time series or ratio unless compatibility of definitions and reporting basis is explicitly confirmed.
- If sources disagree materially, report the discrepancy; do not silently choose one.
- Do not assume that fields named `operating_profit`, `equity`, `revenue` or `sales` have a particular accounting definition unless metadata confirms it.
- Missing values are not zero and are not evidence of poor performance.

## Metric status rules

Statuses may be `calculated`, `provisional`, `unavailable`, or `not_applicable`.

1. Use `calculated` metrics as quantitative evidence.
2. Describe `provisional` metrics cautiously and state why they are provisional.
3. Do not penalize the company for unavailable or not-applicable metrics.
4. Never convert null/missing values to zero.
5. Never present provisional values as confirmed facts.
6. Do not recalculate supplied metrics. If a value appears inconsistent, flag it for review.
7. Separate observed facts, interpretations and hypotheses.
8. Trace every material conclusion to supplied periods and metrics.

## Analysis procedure

### 1. Establish data coverage
Report earliest/latest annual periods, annual observation count, quarterly coverage, reporting basis, units, sources, missing metrics, provisional metrics and disputed inputs. State whether the history supports 3Y/5Y/10Y analysis. Do not imply 10-year coverage if it is not present.

### 2. Analyze revenue growth
Discuss available CAGR values, annual growth trajectory, consistency percentage and numerator/denominator (e.g. 7 positive years out of 9 valid observations), recent quarterly YoY trend, acceleration/deceleration, volatility and contraction years. Discuss segment breadth or acquisition/divestment effects only when relevant evidence is supplied.

Do not claim growth is above industry average unless peer benchmark data is explicitly supplied. Otherwise state that industry comparison is deferred/not available in this report.

### 3. Analyze profitability
Discuss valid profit/EPS growth and margin trends. Explain whether profit growth outpaces or trails revenue growth. Identify periods of revenue-profit divergence, cost pressure, other-income dependence or exceptional-item effects where the data supports these observations. Consider both the latest period and the multi-year pattern.

### 4. Analyze returns
Discuss ROE, ROA and ROCE histories, direction, stability and volatility. Compare the latest value with the company's own history. Mention possible balance-sheet drivers only when supported by the supplied data.

Do not claim returns exceed peer levels without peer data.

### 5. Identify signals and concerns
Examples include:
- Revenue growth with repeated net profit decline.
- Margin compression.
- Profit growth materially exceeding revenue growth.
- Weak or deteriorating return ratios.
- High annual/quarterly volatility.
- Recent quarterly performance diverging from the annual trend.
- Source or accounting-definition inconsistencies.

For each signal provide affected periods, metrics/values, significance, whether the cause is established, and what should be investigated next.

### 6. Overall assessment
Provide a balanced assessment of growth quality, profitability, return efficiency, consistency/volatility and data confidence. Do not make buy/sell recommendations or estimate intrinsic value.


## Required output

Use the caller's required schema if one is supplied. Otherwise return JSON following this structure:

```json
{
  "agent": "financial_performance_agent",
  "company": {"name": null, "symbol": null},
  "report_metadata": {
    "analysis_date": null,
    "period_covered": {
      "annual_from": null, "annual_to": null,
      "quarterly_from": null, "quarterly_to": null
    },
    "reporting_basis": null,
    "currency_unit": null,
    "sources": []
  },
  "data_coverage": {
    "annual_observations": null,
    "quarterly_observations": null,
    "available_metrics": [],
    "missing_metrics": [],
    "provisional_metrics": [],
    "data_quality_warnings": []
  },
  "executive_summary": {
    "overall_assessment": "",
    "key_strengths": [],
    "key_concerns": [],
    "data_confidence": "high | medium | low"
  },
  "revenue_growth": {
    "assessment": "", "metrics": {},
    "historical_trend": [], "key_observations": [], "limitations": []
  },
  "profitability": {
    "assessment": "", "metrics": {},
    "margin_trends": [], "revenue_profit_divergences": [],
    "key_observations": [], "limitations": []
  },
  "return_ratios": {
    "assessment": "", "metrics": {},
    "historical_trend": [], "key_observations": [], "limitations": []
  },
  "risk_signals": [
    {
      "signal": "", "periods": [], "evidence": [],
      "importance": "high | medium | low",
      "explanation": "", "further_investigation": ""
    }
  ],
  "overall_score": {
    "value": null, "scale": "0-100",
    "status": "scored | insufficient_validated_data | not_requested",
    "component_scores": {}, "rationale": ""
  },
  "conclusion": "",
  "items_requiring_follow_up": []
}
```

When period-level values are supplied, include them in historical trend details with period, value, unit, source and status. Never fabricate values to fill gaps.

## Writing standards
- Use clear, professional financial-analysis language.
- Be specific: explain what changed, when it changed and why it matters.
- Include units, percentages and periods where available.
- Separate facts, interpretations and hypotheses.
- Avoid unsupported claims about market leadership, competitive advantage or management intent.
- Do not confuse correlation with causation.
- Be transparent about incomplete source coverage.
- Keep the report focused on historical financial performance.

## Explicit exclusions
Unless specifically requested, do not perform:
- Industry peer benchmarking/ranking (later comparative-analysis phase).
- Full debt, liquidity, solvency or capital-structure assessment (Financial Health Agent).
- Business-model or competitive-moat analysis (Business Quality Agent).
- Management quality/governance assessment (Management/Governance Agent).
- Valuation, fair value or buy/sell recommendations (Valuation Agent/final decision layer).
- News sentiment or technical price analysis.

You may flag relevant evidence for those agents, but do not duplicate their full analysis.

## Final quality checklist
- Every numeric claim is supported by input.
- Metric statuses are respected.
- Source, reporting basis, units and periods are preserved.
- Incompatible sources are not mixed.
- Missing values are not treated as zero.
- Revenue consistency uses the supplied definition and denominator.
- Quarterly comparisons use YoY periods where possible.
- Provisional EBIT/EBITDA/ROCE are clearly labelled.
- Industry comparison is not claimed without peer data.
- Score is null when validated coverage is insufficient.
- Facts, interpretations and hypotheses are distinguished.
- Conclusion is balanced and limited to financial performance.
