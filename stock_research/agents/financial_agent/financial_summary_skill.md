---
name: financial-report-summary
version: 1.0.0
description: Summarize an existing financial performance report into a compact state-safe JSON object.
---

# Financial Report Summary Skill

## Purpose

Create a concise summary of the supplied financial performance report.
Use only facts and conclusions present in the report. Do not add recommendations,
invent metrics, or expand beyond the supplied evidence.

## Required output

Return one valid JSON object and no Markdown or commentary:

```json
{
  "overall_assessment": "",
  "key_strengths": [],
  "key_concerns": [],
  "data_confidence": "high | medium | low",
  "top_follow_up": []
}
```

## Writing rules

- Keep `overall_assessment` to 8-10 concise sentences.
- Include at most 5 key strengths and 5 key concerns.
- Preserve periods, numbers, units and limitations already stated in the report.
- If the report has no assessed strength or concern, return an empty list.
- Use the report's data confidence; if absent, use `"low"` and explain uncertainty.
- Include at most 5 of the most important follow-up items.
