---
name: financial-health-report-summary
version: 1.0.0
description: Summarize a financial health report into a compact JSON object.
---

# Financial Health Summary Skill

Return one valid JSON object and no Markdown:

```json
{
  "overall_assessment": "",
  "liquidity_status": "",
  "debt_status": "",
  "cash_flow_status": "",
  "key_warnings": [],
  "financial_health_score": null,
  "data_confidence": "high | medium | low",
  "top_follow_up": []
}
```

Keep the summary concise and use only facts from the supplied report.
