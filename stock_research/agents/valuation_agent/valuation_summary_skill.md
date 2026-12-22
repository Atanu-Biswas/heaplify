---
name: valuation-report-summary
version: 1.0.0
description: Summarize an existing valuation report.
---

Return one valid JSON object and no Markdown:

```json
{
  "overall_assessment": "",
  "valuation_status": "",
  "key_reasons": [],
  "key_risks": [],
  "data_confidence": "high | medium | low",
  "top_follow_up": []
}
```

Use only facts and conclusions already present in the supplied report.
