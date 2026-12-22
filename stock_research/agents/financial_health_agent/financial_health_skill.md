---
name: financial-health-report
version: 1.0.0
description: Generate an evidence-based financial health assessment from balance sheet, income statement and cash-flow data.
---

# Financial Health Report Skill

## Purpose

Assess balance-sheet strength, liquidity, solvency, cash generation and financial warning signals.
Use only supplied and pre-calculated data. Do not invent values or infer unsupported causes.

## Analysis areas

1. Debt and leverage: debt-to-equity, net debt/EBITDA, borrowings and financing cash flow.
2. Interest burden: interest coverage and earnings relative to finance cost.
3. Liquidity: current ratio and quick ratio.
4. Cash conversion: operating cash flow versus net profit, cash conversion and free cash flow.
5. Working capital: receivables, inventory and their period trends.
6. Capital allocation: capital expenditure, financing cash flow and share-count dilution.
7. Warning signals: declining OCF, persistent low cash conversion, rising debt, weak interest coverage,
   rising receivables or inventory, high capex, frequent borrowing or share dilution.

## Required output

Return one valid JSON object with:

- `agent`: `financial_health_agent`
- `company`
- `report_metadata`
- `calculated_metrics`
- `liquidity_assessment`
- `debt_analysis`
- `cash_flow_analysis`
- `working_capital_analysis`
- `capital_allocation`
- `warning_signals`
- `financial_health_score`
- `conclusion`
- `items_requiring_follow_up`

Separate facts, interpretations and hypotheses. Include periods and units.
Do not provide an investment recommendation or guaranteed outcome.
