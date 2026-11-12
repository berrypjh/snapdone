# run typing-golden

- mode: replay · status: partial
- dataset: typing-fixture v1 · software-fixture · dev · 8 cases · selection d3611e32ac5f
- policy: image-typing-exact-v1
- official benchmark gate: NOT eligible — run is partial: some invocations did not run; mode is replay, not a live measurement; dataset tier is software-fixture, not golden-benchmark; variant tv trial 1 is incomplete

No single aggregate score is produced. Quality, reliability, latency, and cost are separate tables.

## variant tv

openai · test-model · trials 1

answers: recorded predictions re-scored — no model was called in this run; not model performance

### execution

| selected | invocations | attempted | completed | failed | timed-out | unsupported | not-run | cancelled | missing |
|---|---|---|---|---|---|---|---|---|---|
| 8 | 8 | 7 | 5 | 2 | 0 | 0 | 1 | 0 | 0 |

outcome: passed 3 · failed 2 · unscored 3 (errors and not-run stay in the accuracy denominator)

### quality — trial 1 (image-typing-exact-v1)

incomplete: 1 not run and 0 unsupported of 8 selected

| selected | attempted | valid predictions | contract errors | call failures | unsupported | not run | correct |
|---|---|---|---|---|---|---|---|
| 8 | 7 | 5 | 1 | 1 | 0 | 1 | 3 |

| metric | value | denominator |
|---|---|---|
| accuracy | 0.3750 | 8 selected |
| answered accuracy | 0.6000 | 5 valid predictions |
| macro F1 | 0.4583 | 4 types with gold |

| type | support | correct | accuracy | predicted | precision | F1 |
|---|---|---|---|---|---|---|
| text | 2 | 1 | 0.5000 | 1 | 1.0000 | 0.6667 |
| receipt | 2 | 1 | 0.5000 | 2 | 0.5000 | 0.5000 |
| unsupported | 2 | 1 | 0.5000 | 1 | 1.0000 | 0.6667 |
| ambiguous | 2 | 0 | 0.0000 | 1 | 0.0000 | 0.0000 |

confusion (rows gold, columns answer; __invalid__ = no answer inside the contract)

| gold | text | receipt | unsupported | ambiguous | __invalid__ |
|---|---|---|---|---|---|
| text | 1 | 0 | 0 | 0 | 1 |
| receipt | 0 | 1 | 0 | 1 | 0 |
| unsupported | 0 | 0 | 1 | 0 | 1 |
| ambiguous | 0 | 1 | 0 | 0 | 1 |

accuracy = correct / selected: failed, timed-out, contract-error, unsupported, not-run, and missing invocations count as wrong; answeredAccuracy = correct / validPredictions; per type, accuracy = correct / support (recall) and precision = correct / predicted as that type

### reliability

| attempted | completed | completion rate | wire calls |
|---|---|---|---|
| 7 | 5 | 0.7143 | 0 |

errors by class: contract 1 provider 1

errors by kind: contract 1 http-status 1

### latency (ms)

| set | n | mean | median | p95 | note |
|---|---|---|---|---|---|
| attempted | 0 | not-applicable (replay: latency is not measured) | not-applicable (replay: latency is not measured) | not-applicable (replay: latency is not measured) | replay: latency is not measured |
| completed | 0 | not-applicable (replay: latency is not measured) | not-applicable (replay: latency is not measured) | not-applicable (replay: latency is not measured) | replay: latency is not measured |

adapter wall time per invocation in ms; attempted includes timed-out and failed; mean = sum/n; median averages the two middle values for even n; p95 = value at rank ceil(0.95*n) (nearest-rank)

### cost

| wire calls | input tokens | output tokens | usage known | usage unknown | estimated | actual |
|---|---|---|---|---|---|---|
| 0 | unavailable (no invocation reported usage) | unavailable (no invocation reported usage) | 0 | 7 | unavailable (no price table) | unavailable (provider invoices are not read) |
