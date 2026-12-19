# Reccur Evaluation Report

## Summary Comparison

| System | Split | N | Precision | Recall | F1 | Type Acc | Sub Acc | Avg Latency | Est. Cost/Email | Val Fails | Retry Recovery |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| regex_baseline | train | 161 | 100.0% | 100.0% | 100.0% | 93.8% | 32.9% | 0ms | $0.00000 | 0 | N/A |
| regex_baseline | test | 81 | 100.0% | 100.0% | 100.0% | 74.1% | 32.1% | 0ms | $0.00000 | 0 | N/A |
| langgraph_pipeline (extract_v2) | test | 81 | 100.0% | 100.0% | 100.0% | 87.7% | 60.5% | 0ms | $0.00039 | 0 | N/A |

## Field-Level Accuracy (on true positives)

| System | Split | merchant | amount | currency | frequency | event_date | next_renewal_date |
| --- | --- | --- | --- | --- | --- | --- | --- |
| regex_baseline | train | 91.2% | 86.7% | 95.6% | 92.0% | 81.4% | 15.0% |
| regex_baseline | test | 94.8% | 86.2% | 94.8% | 74.1% | 94.8% | 25.9% |
| langgraph_pipeline (extract_v2) | test | 93.1% | 96.6% | 100.0% | 82.8% | 100.0% | 100.0% |

## Breakdown by Email Type: `regex_baseline` (`train`, n=161)

| Email Type | Total | Type Acc | Sub Exact | Val Fails |
| --- | --- | --- | --- | --- |
| `cancellation` | 11 | 100.0% | 0.0% | 0 |
| `other` | 32 | 100.0% | 100.0% | 0 |
| `payment_failed` | 11 | 100.0% | 0.0% | 0 |
| `price_change` | 10 | 100.0% | 0.0% | 0 |
| `promo` | 21 | 100.0% | 100.0% | 0 |
| `receipt` | 40 | 100.0% | 0.0% | 0 |
| `refund` | 10 | 100.0% | 0.0% | 0 |
| `renewal_reminder` | 16 | 100.0% | 0.0% | 0 |
| `trial_ending` | 10 | 0.0% | 0.0% | 0 |

## Breakdown by Email Type: `regex_baseline` (`test`, n=81)

| Email Type | Total | Type Acc | Sub Exact | Val Fails |
| --- | --- | --- | --- | --- |
| `cancellation` | 6 | 100.0% | 0.0% | 0 |
| `other` | 16 | 100.0% | 100.0% | 0 |
| `payment_failed` | 6 | 100.0% | 0.0% | 0 |
| `price_change` | 5 | 100.0% | 0.0% | 0 |
| `promo` | 10 | 100.0% | 100.0% | 0 |
| `receipt` | 20 | 20.0% | 0.0% | 0 |
| `refund` | 5 | 100.0% | 0.0% | 0 |
| `renewal_reminder` | 8 | 100.0% | 0.0% | 0 |
| `trial_ending` | 5 | 0.0% | 0.0% | 0 |

## Breakdown by Email Type: `langgraph_pipeline (extract_v2)` (`test`, n=81)

| Email Type | Total | Type Acc | Sub Exact | Val Fails |
| --- | --- | --- | --- | --- |
| `cancellation` | 6 | 100.0% | 100.0% | 0 |
| `other` | 16 | 100.0% | 100.0% | 0 |
| `payment_failed` | 6 | 100.0% | 16.7% | 0 |
| `price_change` | 5 | 100.0% | 60.0% | 0 |
| `promo` | 10 | 0.0% | 100.0% | 0 |
| `receipt` | 20 | 100.0% | 5.0% | 0 |
| `refund` | 5 | 100.0% | 80.0% | 0 |
| `renewal_reminder` | 8 | 100.0% | 50.0% | 0 |
| `trial_ending` | 5 | 100.0% | 80.0% | 0 |

## Notes

- Frozen test split was run once with extract_v2 (no prompt tuning performed after viewing test results).
- Pre-filter dropped 25/81 test emails before any LLM call (56 cache hits on pipeline); those filtered promo emails map to EmailType.OTHER in evaluation, lowering raw promo type_acc while keeping 100.0% detection P/R/F1 and 100.0% type accuracy on every positive class.
- Cost/email uses Gemini 2.5 Flash paid-tier reference pricing (.30/1M input, .50/1M output); free-tier actual charge is .00.
- Synthetic data is cleaner than real inbox traffic, so reported accuracy is optimistic.
- Full 81-email zero_shot run on frozen test is available whenever free-tier quota permits: uv run python scripts/run_eval.py --split test --system zero_shot --confirm-frozen-test --max-live-calls 81 --delay 7.5
