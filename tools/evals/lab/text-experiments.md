# 분류 · 추출 · 번역 실험

`text/extract_and_translate`와 제품 유형 판단을 개선하기 위한 실험 계획과, Go 평가 과제로 넘길 입력이다. 연구 전용이고 점수는 Go(`pnpm eval replay`)만 낸다. notebook은 `01_classification` · `02_extraction` · `03_translation`이다([README.md](README.md#notebook)).

## 현재 상태

| 과제                     | notebook | fixture 실행 | Go 채점                                  |
| ------------------------ | -------- | ------------ | ---------------------------------------- |
| `image-typing`           | 01       | 됨           | replay 됨 · 비교 됨. live adapter 없음   |
| `image-classification`   | 01       | 됨           | replay 됨                                |
| `text-extraction`        | 02 · 03  | 됨           | replay 됨                                |
| `text-extraction-fields` | 02       | 됨           | text-extraction replay 됨(text + fields) |
| `receipt-fields`         | 02       | 됨           | **미지원** — 원문이 없어 text 채점 불가  |
| `translation`            | 03       | 됨           | 확정 원문만 replay. 연쇄는 연구 전용     |
| `extract-and-translate`  | 03       | 됨           | 원문 부분만 text-extraction replay       |

"fixture 실행 됨"은 smoke 답으로 해석 · 상태 · 저장 · replay · compare 흐름이 돈다는 뜻이다. 실제 모델 호출 · 모델 품질 · 제품 경로는 이 저장소에서 아직 측정하지 않았다.

| 검증 수준                                          | 상태                                                                                                                                                      |
| -------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| fixture(smoke · 규칙 기준선 → Go replay · compare) | 됨 — 분류(유형) · OCR · 원문 + 필드 · gold-text 번역. 번역 smoke 하나와 E2E smoke는 답 없는 case가 있어 partial(원인 표시), `translation-complete`는 완결 |
| 실제 provider 관측                                 | 안 함 — 호출 허용 · 예산 · 모델이 정해지지 않았다                                                                                                         |
| 실제 데이터 품질                                   | 안 함 — 실사진 · 사람 검토 정답 · held-out이 없다. 모든 dataset이 합성 `software-fixture`                                                                 |
| 제품 Go 경로(`TypeImage` · `Act`)                  | 안 함 — 평가 live adapter가 없다. lab의 제품 지시문 호출은 Python 복사본이다                                                                              |

후보 결론은 위 세 수준이 채워지기 전까지 미정이다. 공개 근거는 `catalog/public-evidence.json`(내부 측정과 분리).

## 이름

| 이름                    | 가리키는 것                                                                                        | 답                                                 |
| ----------------------- | -------------------------------------------------------------------------------------------------- | -------------------------------------------------- |
| `image-classification`  | `Classifier.Classify`(`apps/api/internal/processing/result.go`) — 평가 계약, hash 고정             | category · facts · suggestedAction · confidence    |
| `image-typing`          | 제품 `Typer.TypeImage`(`typing.go`) — 처리 경로를 정한다                                           | text · receipt · unsupported · ambiguous           |
| `text-extraction`       | 이미지 → 읽은 원문. 제품 `extract_text` 응답 모양(`readable` · `original`)                         | 원문                                               |
| `translation`           | 확정 원문 · 출발 언어 · 목표 언어 → 번역. 제품 번역 필드 모양(`translationNeeded` · `translation`) | 번역                                               |
| `extract-and-translate` | 제품 통합 동작(`action.go` `translateSpec`) — 이미지 한 번에 원문 + 번역                           | 원문 · 번역                                        |
| `receipt-fields`        | 제품 `record_expense`(`receipt.go` `expenseSpec`) — 이미지 → 지출 정보 다섯 필드                   | merchant · date · total · currency · paymentMethod |

분류 결과를 유형 판단의 정답이나 예측으로 바꾸지 않는다. 둘은 다른 지시 · 다른 계약이다.

## 비교 대상과 기준선

제품 비교 대상은 기존 통합 동작이다. 운영 모델은 `PROCESSING_MODEL` 하나를 분류 · 유형 판단 · 실행이 함께 쓰므로, 모델만 바꾸는 후보는 이 단계에서 운영에 넣지 않는다.

| 기준선                 | 입력      | 후보 설정                                                                               | 상태                                          |
| ---------------------- | --------- | --------------------------------------------------------------------------------------- | --------------------------------------------- |
| 같은 이미지(제품 통합) | 이미지    | `prompts/product-extract-and-translate.md` · 운영 모델                                  | **미측정** — 실제 기존 경로 출력이 없다       |
| 독립 OCR               | 이미지    | `prompts/product-extract-text.md` · 운영 모델                                           | **미측정**                                    |
| 독립 번역              | gold 원문 | `prompts/translate-text-v1.md` · 운영 모델                                              | **미측정**                                    |
| 제품 유형 판단         | 이미지    | `prompts/product-typing.md` · 운영 모델                                                 | **미측정**                                    |
| 원문 + 영수증 필드     | 이미지    | `prompts/ocr-receipt-fields-v1.md`(제품 문장을 이은 연구 후보) · 운영 모델              | **미측정**                                    |
| 영수증 필드만          | 이미지    | `prompts/product-record-expense.md` · 운영 모델                                         | **미측정** — 원문이 없어 Go 채점 없음         |
| 규칙 바닥값            | —         | OCR `empty_text_baseline` · 번역 `copy_source_baseline` · 유형 `constant_type_baseline` | 실행 가능. 모델 성능이 아니다                 |
| 분류                   | 이미지    | Go `baseline-always-other` · `baseline-nearest-case`                                    | 실행 가능(`sample-classification-boundaries`) |

`prompts/product-*.md`는 production 지시문의 연구용 복사본이다. 한 줄이라도 Go 소스와 달라지면 `tests/test_tasks.py`가 실패한다.

첫 후보는 **지시문 하나 또는 모델 하나만** 바꾼다. 지시문 후보는 `translateSpec` 하나만 바꾸는 쪽을 먼저 본다 — 다른 처리 방식과 분류 hash에 영향이 없다.

## 후보 등록

notebook 설정 셀의 `CANDIDATES`에 과제(step)마다 모드별 후보를 둔다(`runner`).

| kind                                                  | 만드는 법                                                                                        |
| ----------------------------------------------------- | ------------------------------------------------------------------------------------------------ |
| `fixed-prompt-model` · `general-llm` · `open-weights` | `runner.provider_arm(id, provider, model, prompt_file)` — Claude 또는 OpenAI 호환(Ollama · vLLM) |
| `product-integrated`                                  | `provider_arm(..., kind="product-integrated")` + `EXTRACT_AND_TRANSLATE`                         |
| `ocr-engine` · `translation-dedicated`                | `runner.Arm(Candidate(...), make)` — `make`가 `tasks.function_caller(fn)`를 돌려준다             |
| `rule-baseline` · `smoke-fixture`                     | `runner.rule_arm` · `runner.fixture_arm`                                                         |

RAG · fine-tuning · 앙상블은 가설 후보로만 적는다. 그 기법을 썼다는 것은 채택 근거가 아니다. 채택은 Go 비교 · gate로만 한다.

## 실행 조건

- notebook 기본은 `MODE = "fixture"`(smoke 재생)이고 네트워크를 쓰지 않는다. `"dry-run"`은 provider 후보로 계획만 만들고 모든 행이 not-run이다
- 실제 호출(`"provider"`)은 셋이 모두 있어야 한다: `ALLOW_EXTERNAL = True`(공급자 · 데이터 외부 전송 승인), 모든 case의 `transfer:external-ok` 태그(`research.transfer_blockers`), 계획 전체 호출 수 `<= MAX_CALLS`
- `MAX_CALLS`는 **notebook 한 번 실행 계획 전체의 논리 호출 수**다. 후보 × case × trial과 연쇄 · 통합 step을 합산하고, 계획 하나가 `CallBudget` 하나를 함께 쓴다. 연구 호출은 자동 재시도하지 않아(`MAX_RETRIES = 0`) HTTP 요청 수가 호출 수를 넘지 않는다
- 비용 한도는 코드가 강제하지 않는다. 호출 상한은 금액 상한이 아니고, 비용은 미측정이다

## 산출물

run 하나가 `lab/out/<runId>/`(git 제외)에 남기는 파일은 [README.md](README.md#출력)에 있다. 정식 replay 기록과 연구 기록은 파일이 다르다. 공급자 원문(envelope · raw text)과 key는 파일에 쓰지 않는다. 운영 · 승인 데이터로 돌린 run은 저장소 밖 접근 제한 위치를 `OUT`으로 쓴다.

번역 요청에는 `input.text`의 원문 · 출발 언어 · 목표 언어만 간다. reference 번역 · 중요 구간 accepted 값 · OCR 정답 · annotation은 모델 요청에 넣지 않는다(`tests/test_runner.py`).

## 데이터

| dataset                            | 어디            | 과제                 | split                       |
| ---------------------------------- | --------------- | -------------------- | --------------------------- |
| `sample-ocr-boundaries`            | `datasets/`(Go) | text-extraction      | dev 5 · validation 1        |
| `sample-translation-boundaries`    | `datasets/`(Go) | translation          | dev 9 · validation 1(draft) |
| `sample-classification-boundaries` | `datasets/`(Go) | image-classification | dev 3                       |
| `sample-image-typing`              | `datasets/`(Go) | image-typing         | dev 4 · validation 1        |

원문 + 영수증 필드(`ocr-fields`)는 `sample-receipt-extraction`(`datasets/`, text-extraction, dev 5)을 쓴다: 합계 vs 공급가액 · 결제일 vs 출력일 · 소수점 금액 · 인쇄되지 않은 값(field 계약에 두지 않음, 내면 초과 필드 진단) · 읽을 수 없는 흐린 이미지(정답 원문 빈 문자열). 필드만 내는 `receipt-fields`는 `sample-image-typing`의 receipt · ambiguous 이미지를 쓰고 채점하지 않는다.

- 모두 합성(`privacy: synthetic`, CC0)이고 `software-fixture`다. benchmark가 아니다. 이미지는 `scripts/render_fixtures.py`로 그렸다
- 태그: `language:<code>` · `capture:<synthetic-render|screenshot|photo|scan>` · `quality:<clean|blurred|...>` · `layout:<...>` · `mixed-language` · `boundary:<...>` · `variant:<crop|format|rescan>` · `transfer:external-ok`
- 같은 문서의 크롭 · 재촬영 · 스캔 · 서식 변형은 `sourceGroupId` 하나로 묶는다(`en-hours` · `en-hours-crop`, `tr-date` · `tr-date-format`). Go가 split 사이 누출을 거절한다
- 일본어 · 중국어 OCR case는 `tokenizer`를 두지 않는다. 공백 단위 WER가 맞지 않아 Go가 WER를 not-applicable로, CER만 낸다. 한국어 · 영어는 `whitespace`
- 번역 reference는 사람 검토 전(`draft`)이다. replay에 `--allow-drafts`가 필요하다. validation case는 사람 검토(`method: human`) 전까지 eligible이 아니다
- held-out은 비어 있다. 최종 평가 담당자가 따로 고정하고 lab은 열지 않는다(`allow_held_out`)

빈틈 — 다음에 모을 것:

- 실촬영 · 스캔 · 흐림 · 기울어짐 · 세로쓰기(`columns-right-to-left`) · 표 레이아웃
- 영수증 · 주문서의 결제 여부 경계 사례(유형 판단 ambiguous)를 유형마다 10건 이상
- 번역 reference의 사람 검토, 금액 · 날짜 · 고유명사 · 부정 표현의 언어별 사례
- 실제 제품 경로(`extract_and_translate`)의 기존 출력

## Go 연결

`image-typing`은 Go 과제다([agent-evaluation.md](../../../docs/architecture/agent-evaluation.md#image-typing--계약과-metric-internalevaluationimagetypinggo)).

- 데이터 — `tools/evals/datasets/sample-image-typing/`(한 곳에서만 관리). 정답은 `expected.imageTyping.imageType`. validation 1건은 `agent-visual`이라 채점 자격이 없고 Go가 이유를 말한다
- 예측 — replay 줄 `{"variantId", "caseId", "trial", "status", "imageType"}`(`tasks.to_replay`). 어휘 밖 답은 연구 기록에 원래 값(`output.imageType`)으로 남고, replay에는 `failure.class: contract`인 failed 줄로 나간다
- 남은 것 — live adapter(`TypeImage` 호출)와 필드 정답이 있는 영수증 dataset

연쇄(조건 2)는 `runner.saved_ocr`가 저장된 02 run의 dataset 이름 · version · split · case 내용 hash · 이미지 hash를 지금 연 OCR dataset과 대조한 case만 잇는다. 연구 기록의 `upstream`에 run · case · 상태 · 이미지 hash · 실제 OCR 원문과 hash가 남는다.

원문 · 번역 결과의 식별 키:

| 결과                       | `task`                | `input`    | `caseId`     | 짝을 찾는 키                                          |
| -------------------------- | --------------------- | ---------- | ------------ | ----------------------------------------------------- |
| 확정 원문 번역(정식)       | translation           | gold-text  | 번역 case id | —                                                     |
| OCR 원문                   | text-extraction       | image      | OCR case id  | —                                                     |
| 연쇄 진단(OCR → 번역)      | translation           | ocr-output | OCR case id  | `upstream.{runId, caseId}` · `gold.{dataset, caseId}` |
| 같은 이미지 E2E(제품 통합) | extract-and-translate | image      | OCR case id  | `tasks.gold_pairs`로 번역 case                        |

OCR case와 번역 case는 같은 `sourceGroupId`이고 OCR 정답 원문이 번역 입력 원문과 같을 때 짝이다(`tasks.gold_pairs`). 연쇄 진단과 E2E 번역은 gold 원문 번역 점수와 합치지 않는다.
