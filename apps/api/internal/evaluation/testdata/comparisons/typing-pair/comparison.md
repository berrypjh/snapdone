# comparison typing-pair

- baseline: run typing-base · variant tv (openai test-model) · trial 1
- candidate: run typing-cand · variant tv (openai test-model) · trial 1
- dataset: typing-fixture v1 · dev · selection d3611e32ac5f · policy image-typing-exact-v1
- warning: small sample: 8 paired cases; differences may be noise and no significance test is applied

descriptive only: on 8 paired cases the quality axis has 1 metrics improved, 2 regressed, 4 unchanged; case checks: 1 fixed, 1 newly failed; cases: 0 newly errored, 0 new critical; not compared: latency, cost. No statistical significance or superiority is claimed.

## quality

| metric | direction | baseline | candidate | Δ | Δ pp | rel % | change |
|---|---|---|---|---|---|---|---|
| accuracy | higher-is-better | 0.3750 | 0.3750 | 0.0000 | 0.0000 | 0.0000 | unchanged |
| answered-accuracy | higher-is-better | 0.5000 | 0.5000 | 0.0000 | 0.0000 | 0.0000 | unchanged |
| macro-f1 | higher-is-better | 0.4333 | 0.2917 | -0.1417 | -14.1667 | -32.6923 | regressed |
| type-accuracy:text | higher-is-better | 0.5000 | 0.0000 | -0.5000 | -50.0000 | -100.0000 | regressed |
| type-accuracy:receipt | higher-is-better | 0.5000 | 1.0000 | 0.5000 | 50.0000 | 100.0000 | improved |
| type-accuracy:unsupported | higher-is-better | 0.5000 | 0.5000 | 0.0000 | 0.0000 | 0.0000 | unchanged |
| type-accuracy:ambiguous | higher-is-better | 0.0000 | 0.0000 | 0.0000 | 0.0000 | not-applicable (baseline is 0; relative change is undefined) | unchanged |

## reliability

| metric | direction | baseline | candidate | Δ | Δ pp | rel % | change |
|---|---|---|---|---|---|---|---|
| completion-rate | higher-is-better | 0.7500 | 0.7500 | 0.0000 | 0.0000 | 0.0000 | unchanged |
| failed | lower-is-better | 2.0000 | 2.0000 | 0.0000 | not-applicable (not a rate) | 0.0000 | unchanged |
| timed-out | lower-is-better | 0.0000 | 0.0000 | 0.0000 | not-applicable (not a rate) | not-applicable (baseline is 0; relative change is undefined) | unchanged |
| wire-calls | lower-is-better | 0.0000 | 0.0000 | 0.0000 | not-applicable (not a rate) | not-applicable (baseline is 0; relative change is undefined) | unchanged |

## latency

not compared: latency is measured only in live runs

## cost

not compared: baseline usage is unavailable (no invocation reported usage)

## per-label (category)

| label | support | f1 baseline | f1 candidate | f1 Δ pp | change | recall Δ pp | precision Δ pp |
|---|---|---|---|---|---|---|---|
| text | 2 | 0.6667 | 0.0000 | -66.6667 | regressed | -50.0000 | not-applicable (baseline or candidate value is not measured) |
| receipt | 2 | 0.4000 | 0.6667 | 26.6667 | improved | 50.0000 | 16.6667 |
| unsupported | 2 | 0.6667 | 0.5000 | -16.6667 | regressed | 0.0000 | -50.0000 |
| ambiguous | 2 | 0.0000 | 0.0000 | 0.0000 | unchanged | 0.0000 | not-applicable (baseline or candidate value is not measured) |

## confidence slices (diagnostic, no calibration)

| level | baseline n | baseline accuracy | baseline non-none | candidate n | candidate accuracy | candidate non-none |
|---|---|---|---|---|---|---|

## cases (8 paired, 0 unpaired, 2 predictions changed)

### newly failed

| case | check | baseline | candidate | baseline prediction | candidate prediction |
|---|---|---|---|---|---|
| text-1 | image-type | passed | failed | imageType text | imageType unsupported |

### fixed

| case | check | baseline | candidate | baseline prediction | candidate prediction |
|---|---|---|---|---|---|
| receipt-2 | image-type | failed | passed | imageType ambiguous | imageType receipt |

No gate policy given: descriptive comparison only.
