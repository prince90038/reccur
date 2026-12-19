# Reccur Evaluation Report

## Summary Comparison

| System | Split | N | Precision | Recall | F1 | Type Acc | Sub Acc | Avg Latency | Est. Cost/Email | Val Fails | Retry Recovery |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| regex_baseline | train | 4 | 100.0% | 100.0% | 100.0% | 100.0% | 0.0% | 1ms | $0.00000 | 0 | N/A |
| zero_shot (baseline_zero_shot_v1) | train | 4 | 100.0% | 100.0% | 100.0% | 100.0% | 25.0% | 910ms | $0.00045 | 0 | N/A |
| langgraph_pipeline (extract_v2) | train | 4 | 100.0% | 100.0% | 100.0% | 100.0% | 50.0% | 0ms | $0.00061 | 0 | N/A |

## Field-Level Accuracy (on true positives)

| System | Split | merchant | amount | currency | frequency | event_date | next_renewal_date |
| --- | --- | --- | --- | --- | --- | --- | --- |
| regex_baseline | train | 60.0% | 80.0% | 80.0% | 80.0% | 80.0% | 0.0% |
| zero_shot (baseline_zero_shot_v1) | train | 20.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| langgraph_pipeline (extract_v2) | train | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |

## Breakdown by Email Type: `regex_baseline` (`train`, n=4)

| Email Type | Total | Type Acc | Sub Exact | Val Fails |
| --- | --- | --- | --- | --- |
| `cancellation` | 2 | 100.0% | 0.0% | 0 |
| `receipt` | 2 | 100.0% | 0.0% | 0 |

## Breakdown by Email Type: `zero_shot (baseline_zero_shot_v1)` (`train`, n=4)

| Email Type | Total | Type Acc | Sub Exact | Val Fails |
| --- | --- | --- | --- | --- |
| `cancellation` | 2 | 100.0% | 50.0% | 0 |
| `receipt` | 2 | 100.0% | 0.0% | 0 |

## Breakdown by Email Type: `langgraph_pipeline (extract_v2)` (`train`, n=4)

| Email Type | Total | Type Acc | Sub Exact | Val Fails |
| --- | --- | --- | --- | --- |
| `cancellation` | 2 | 100.0% | 50.0% | 0 |
| `receipt` | 2 | 100.0% | 50.0% | 0 |

## Notes

- zero_shot live API calls this run: 4 (cache hits: 0)
- pipeline live API calls this run: 0 (cache hits: 4)
- Cost/email uses Gemini 2.5 Flash paid-tier reference pricing ($0.30/1M input, $2.50/1M output); free-tier actual charge is $0.00.
- Synthetic data is cleaner than real inbox traffic, so reported accuracy is optimistic.
