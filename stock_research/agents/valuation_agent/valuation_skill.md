---
name: valuation-report
version: 1.0.0
description: Generate an evidence-based valuation assessment from calculated valuation metrics.
---

# Valuation Report Skill

## Purpose

Interpret relative, historical and intrinsic valuation outputs. Explain whether a premium or discount appears justified using profitability, growth, balance-sheet quality and scenario assumptions.

## Analysis areas

1. Relative valuation: P/E, P/B, EV/EBITDA, P/S, PEG and EV/Sales.
2. Historical valuation: 5-year average and median, current premium or discount, and look-ahead-bias caveats.
3. Intrinsic valuation: DCF bear/base/bull scenarios and any implemented earnings, FCF or DDM methods.
4. Valuation assessment: classify as potentially undervalued, fairly valued or potentially overvalued, or mark undetermined when evidence is insufficient.

## Data-status distinctions

Clearly distinguish:

- source data genuinely unavailable
- source data available but not mapped or normalized
- calculator method not implemented
- calculation invalid due to inconsistent units or incomplete inputs
- calculation provisional due to unvalidated assumptions

## Metric validation rules

- Do not describe a metric as fully validated when its calculator validation status is
  `provisional` or `unverified`.
- Preserve source, reporting basis, formula, period and limitations from
  `metric_validation`.
- Do not calculate or claim a historical premium/discount when the historical
  sample is marked `insufficient_data`.
- Separate TTM, latest completed annual and historical financial-year-end values.
- Do not override calculation status or comparability status in the LLM report.

## Required output

Return one valid JSON object with:

- `agent`
- `company`
- `report_metadata`
- `relative_valuation`
- `historical_valuation`
- `intrinsic_valuation`
- `valuation_assessment`
- `key_reasons`
- `risks`
- `items_requiring_follow_up`
- `conclusion`

Do not provide a guaranteed return or investment recommendation. Do not invent missing market or financial values.
