# Benchmark Run `local-smoke`

- **Context**: `code-only`
- **Locked Config Hash**: `284498acdacaab39cfabbeb8c9cb4078dbf215aac93ab382c88098198be06708`
- **Rubric Hash**: `cc6834939d05b86436f25f555d9aeba238c183a8849dfdd650284c4cb17e14a3`
- **Ground Truth Hash**: `e2018b6043724f24dc60ee42e509afece923ec4e22041a57b4b9e6a40a716278`

## Provider Coverage & Metrics

| Provider | Completed | Quota Stop | Error | Timeout | Unattempted | Precision | Recall | F1 | Sev Acc | Quiet Acc |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `proofline` | 4 | 0 | 0 | 0 | 0 | 1.000 | 1.000 | 1.000 | 1.000 | - |
| `greptile` | 4 | 0 | 0 | 0 | 0 | 1.000 | 1.000 | 1.000 | 1.000 | - |

## Provider-by-Case Matrix

| Provider | 01 | 02 |
| --- | --- | --- |
| `proofline` | [TP:1 FP:0 FN:0](artifacts/proofline/01/attempt_2/scoring_evidence.json) | [TP:1 FP:0 FN:0](artifacts/proofline/02/attempt_2/scoring_evidence.json) |
| `greptile` | [TP:1 FP:0 FN:0](artifacts/greptile/01/attempt_2/scoring_evidence.json) | [TP:1 FP:0 FN:0](artifacts/greptile/02/attempt_2/scoring_evidence.json) |
