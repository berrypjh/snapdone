# evals lab

`tools/evals` 평가 dataset으로 하는 Python 연구 공간이다. 분류(제품 유형 판단 · 평가 계약 분류) · 추출(OCR · 영수증 필드) · 번역(확정 원문 · OCR 결과)을 실험한다. 계획과 Go로 넘길 것은 [text-experiments.md](text-experiments.md)에 있다.

**연구 전용이다.** 여기서 나온 어느 것도 공식 결과가 아니다. dataset 검증 · benchmark 준비 상태 · 채점 · 비교 · gate와 `tools/evals/results` 아래 모든 파일은 Go(`pnpm eval`)가 맡는다. lab 밖으로 나가는 것은 원시 예측 파일(replay 기록)뿐이고, 그 뜻은 Go가 정한다. 유일한 설계 확장은 [보조 연구 지표](#보조-연구-지표--설계-확장)다 — 공개 도구가 낸 값을 연구 run 옆 파일에 두고 보여 줄 뿐 Go 점수를 대신하지 않는다. 명령을 포함한 전체 흐름은 [`../README.md`](../README.md)에 있다.

## 설치와 실행

[uv](https://docs.astral.sh/uv/)와 Python 3.12 이상이 필요하다. 저장소 루트에서:

```bash
pnpm eval:lab:setup   # uv sync: tools/evals/lab/.venv를 만들고 고정한 의존성을 설치
pnpm eval:lab         # notebooks/에서 JupyterLab (로컬 포트를 연다)
pnpm eval:lab:test    # pytest: loader · 실행 계획 · 가짜 공급자 · Go replay · notebook 정책(새 kernel에서 실행)
```

## Notebook

| notebook                  | 답하는 질문                                                             | Go 채점                                                                                                                             |
| ------------------------- | ----------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| `01_classification.ipynb` | 제품 유형 판단이 text · receipt · unsupported · ambiguous 경계를 가르나 | `image-typing` replay — 정확도 · 유형별 표 · 혼동행렬 · 오분류                                                                      |
| `02_extraction.ipynb`     | A. OCR이 어느 경계에서 틀리나 · B. 원문 + 영수증 필드가 어디서 틀리나   | 둘 다 text-extraction replay(B는 `text` + `fields`). 필드만 내는 `receipt-fields`는 미지원                                          |
| `03_translation.ipynb`    | 확정 원문 · OCR 출력 · 같은 이미지 중 어디서 틀리나                     | 1 gold-text(기본) translation replay. 2 연쇄(opt-in, 저장된 02 run)는 연구 진단. 3 E2E(opt-in)는 원문 부분만 text-extraction replay |

모든 notebook의 흐름은 같다: 목적 · 입출력 계약 → 데이터 · 정답(공통 `datasets.overview`) → 후보 · 실행 조건 → 호출 계획 → 실행 → 사례별 출력 → Go replay → 저장된 결과 · 실패 사례.

맨 위 설정 셀(`parameters` 태그)에서 고른다:

| 설정                   | 뜻                                                                                                                              |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| `MODE`                 | `"fixture"`(기본, `fixtures/smoke` 고정 답과 규칙 기준선) · `"dry-run"`(provider 후보로 계획만, 모든 행 not-run) · `"provider"` |
| `ACTION`               | `"run"`(새 run, `NEW_RUN_ID` · `-2` · `-3` ...) · `"read"`(`READ_RUN_ID`를 읽기만, 모델을 부르지 않음)                          |
| split · case           | `SPLIT`(기본 `dev`) · `CASE_IDS` · `CASE_LIMIT`(notebook마다 이름이 조금 다르다)                                                |
| `CANDIDATES`           | 과제(step)마다 모드별 후보 목록. 과제마다 모델 · 지시문을 따로 고른다                                                           |
| `TRIALS` · `MAX_CALLS` | case마다 반복 횟수, 계획 전체의 공급자 호출 상한                                                                                |
| `OUT` · `RESULTS`      | 연구 기록 위치(기본 `lab/out`), Go 산출물 위치(읽기만)                                                                          |

fixture 답은 사람이 쓴 smoke 자료이고 모델 출력이 아니다. 품질 근거가 아니다. temperature · seed · RAG · fine-tuning은 설정하지 않는다(공급자 기본값, production과 같다).

## 실행 조건과 호출 상한

- fixture · dry-run은 공급자를 부르지 않는다. fixture 모드에 provider 후보가 있으면 계획을 거절한다
- provider는 셋이 모두 있어야 한다: `ALLOW_EXTERNAL = True`, 모든 case의 `transfer:external-ok` 태그, 계획 전체 호출 수 `<= MAX_CALLS`
- **`MAX_CALLS`는 이 notebook에서 한 번 실행하는 계획 전체의 논리 호출 상한이다.** 후보 × case × trial과 연쇄 · 통합 step을 합산해, 넘으면 아무것도 부르기 전에 거절한다. 실행 중에도 계획 하나가 `providers.CallBudget` 하나를 함께 쓰고, 다 쓰면 남은 행은 not-run(`call budget exhausted`)이다
- 연구 호출은 자동 재시도하지 않는다(`providers.MAX_RETRIES = 0`, OpenAI 호환 호출도 재시도 없음). 그래서 HTTP 요청 수는 논리 호출 수를 넘지 않는다(`tests/test_providers.py`가 SDK transport로 고정)
- 별도 kernel의 notebook 셋을 묶는 예산은 없다. 저장된 run을 읽는 것(`ACTION = "read"`, 03의 `UPSTREAM_RUN_ID`)은 다시 부르지 않는다
- 호출 상한은 금액 상한이 아니다. 비용은 재지 않는다(미측정)

## 환경변수

| 변수                | 읽는 곳                                                          |
| ------------------- | ---------------------------------------------------------------- |
| `ANTHROPIC_API_KEY` | `MODE = "provider"`이고 후보의 provider가 `anthropic`일 때       |
| `OPENAI_API_KEY`    | provider가 `openai`일 때(로컬 Ollama · vLLM `base_url`이면 선택) |

key는 호출할 때 환경에서 읽는다. notebook · 예측 파일 · 연구 기록 어디에도 쓰지 않는다. `pnpm eval run`도 같은 이름을 쓴다.

## 출력

`ACTION = "run"` 한 번이 `out/<runId>/`(git 제외)에 쓴다. 디렉터리가 이미 있으면 거절한다(덮어쓰지 않음).

| 파일                                         | 내용                                                                                                                                                                                |
| -------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `plan.json`                                  | 모드 · trial · 연구 질문 · 호출 상한(계획 · 사용 · 최대 HTTP 요청) · step마다 계약(schema 이름 · sha256) · dataset · split · case id · lab selection hash · 후보 · 코드 SHA · dirty |
| `<runId>-<step>-<candidate>.research.jsonl`  | case · trial마다 상태(answered · contract-error · call-failed · not-run) · 출처 · 입력 출처 · 디코딩한 답 · 답한 모델 · 사용량과 그 출처                                            |
| `<runId>-<step>-<candidate>.run.json`        | 그 후보 run의 메타데이터: 지시문 파일 · sha256, 입력 modality(image · text-only) · 전처리 · 실행 설정 · 잠금 파일 hash                                                              |
| `<runId>-<step>-<candidate>.jsonl` · `.json` | Go replay 기록과 자리표시 variant. Go가 아는 과제(image-classification · text-extraction · translation)이고 내보낼 행이 있을 때만                                                   |

공급자 envelope · 원시 응답 · key는 파일에 쓰지 않는다. 측정하지 않은 값은 빠지고 0으로 쓰지 않는다. 남길 replay 기록은 `tools/evals/predictions/`로 옮겨 커밋한다. 정본 산출물(`tools/evals/results/`)은 Go만 쓴다.

## Replay로 넘기기

"Go replay" 셀이 후보 run마다 상태를 보인다:

- `not-scored` — 저장소 루트에서 그대로 실행할 `pnpm eval replay ...` 명령. `RUN_GO_REPLAY = True`면 notebook이 Go eval CLI를 임시 경로에 빌드해 replay를 실행한다(산출물은 Go가 쓴다, `go run`은 종료 코드 3을 1로 바꿔서 쓰지 않는다). partial이면 replay 표에 원인(`no recorded answer ×2` 등)이 나온다. 그 뒤 `scored`가 되고 Go의 판정을 읽는다
- `unsupported` — Go 과제가 없다(`receipt-fields`). 명령을 만들지 않는다
- `research-only` — 연쇄 진단. gold 원문 번역 점수와 합치지 않는다
- `no-replay` — 모든 행이 not-run(dry-run · 빈 선택)

Go 결과가 없으면 "미채점"과 명령만 보인다. Go golden 산출물을 예제로 대신 쓰지 않는다.

## 모듈

| 모듈             | 역할                                                                                                                                                                                                   |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `runner.py`      | notebook 공통 흐름: 후보 · step · `saved_ocr` · `make_plan` · `execute` · `load` · Go 상태 · `replay`(빌드한 Go CLI, policy 선택, partial 원인) · `compare` · `comparability`(평가 조건 대조)          |
| `report.py`      | 후보 비교 보고: Go 품질 · coverage · 실패 유형 · 관측 지연 · token · 비용(단가 출처가 있을 때만 추정) · upstream OCR 관측(별도) · 결론(미정 사유)                                                      |
| `register.py`    | 로컬 dataset 등록(목록 JSON → 계약 그대로 → Go validate) · 빈틈 목록                                                                                                                                   |
| `tasks.py`       | 과제 계약(`TaskSpec`: 분류 · 유형 · OCR · OCR + 영수증 필드(`OCR_FIELDS`, `RECEIPT_FIELD_IDS`) · 영수증 필드만 · 번역 · 통합) · 답 얻는 방법 · `run_task` · 연쇄 입력 · replay 내보내기(text · fields) |
| `datasets.py`    | `load_dataset` · `load_research_fixture` → pandas frame과 원본 case · `overview`. `held-out`은 `allow_held_out=True`가 필요하다(UX 장치, 규칙은 Go)                                                    |
| `providers.py`   | 연구 전용 호출(Claude 공식 SDK, OpenAI 호환 `urllib`) · `CallBudget` · 재시도 0                                                                                                                        |
| `research.py`    | 연구 기록(`CaseRecord`) · run 메타데이터 · 외부 전송 검사 · selection hash · `unique_run_id`                                                                                                           |
| `predictions.py` | Go replay 줄 writer · reader. 올바른 모양만 검사한다                                                                                                                                                   |
| `analysis.py`    | RESEARCH-ONLY DIAGNOSTICS: 정답 × 답 표 · 태그별 상태 · 문자 차이 · 줄 순서 · 필드 진단 · 번역 보기 · 연쇄 보기(`chain_rows`) · 분류 confidence 임계값 연구(legacy)                                    |
| `auxmetrics.py`  | 보조 연구 지표 wrapper(SacreBLEU chrF · COMET, 선택 실행) · 파일 저장 · 공통 case 짝 비교                                                                                                              |
| `reviews.py`     | 사람 의미 검토 기록(`human-reviews.jsonl`)                                                                                                                                                             |
| `artifacts.py`   | Go 정본 run 읽기 전용(`load_run` — case 행과 Go metric 원본, `text_quality` · `text_case_metrics` — OCR · 필드 지표 표, `image_typing_quality`, `variant_costs`)                                       |
| `plots.py`       | 막대 · 이미지 미리보기 · sweep 그래프                                                                                                                                                                  |
| `experiments.py` | 이전 분류 notebook API(`run_classification_experiment` · `export_predictions`). 호환용이고 notebook은 `runner`를 쓴다                                                                                  |

`tasks.VOCABULARY`는 production 분류 label의 연구용 복사본이고 `prompts/product-*.md`는 production 지시문의 복사본이다. 어긋나면 Go가 replay를 거절하거나 `tests/test_tasks.py`가 실패한다.

## 보조 연구 지표 — 설계 확장

번역의 의미 품질은 Go가 재지 않는다(semantic · BLEU · chrF `unsupported`). `03_translation`은 공개 도구를 선택적으로 실행해 **보조 연구 지표**를 낼 수 있다(`auxmetrics.py`). 정본이 아니다.

| 규칙 | 내용                                                                                                                                                                                                                                                   |
| ---- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| 도구 | SacreBLEU `CHRF`(문자 n-gram 표면 일치, 기본 char 6 · word 0 · beta 2) · COMET(`unbabel-comet`, 학습 기반 품질 추정, 기본 `Unbabel/wmt22-comet-da`). 직접 구현하지 않는다                                                                              |
| 설치 | 기본 의존성이 아니다. 없으면 `not-installed`, COMET checkpoint 경로가 없고 `COMET_ALLOW_DOWNLOAD = False`면 `not-measured`. 설치는 저장소 승인 절차(`uv add --group aux …`)                                                                            |
| 위치 | 연구 run의 `OUT/<runId>/<candidateRunId>.aux-<metric>.json`, schema `snapdone-lab-aux-metrics/v1`. 덮어쓰지 않는다. 저장소 밖 `OUT`의 run은 그 밖에만 쓴다                                                                                             |
| 내용 | run · step · 후보 · case · trial, 입력 · 출력 · reference sha256, reference 규칙(chrF 전체 reference · COMET 첫 reference), metric · package version · signature 또는 checkpoint, 상태, coverage(선택 · 답 · 계약 오류 · 호출 실패 · 미실행 · 채점 수) |
| 대상 | 기본은 gold-text 번역. 연쇄는 `inputs=("ocr-output",)`을 명시할 때만                                                                                                                                                                                   |
| 집계 | chrF는 corpus 점수와 문장 평균을 따로 둔다. 후보 비교(`auxmetrics.paired`)는 공통으로 채점된 case만 짝짓고 각자의 선택 · 실패 · 누락 수를 함께 낸다                                                                                                    |
| 경계 | `ReplayRecord` · Go summary · comparison · gate에 들어가지 않는다. COMET 점수는 정답 확률이나 채택 판정이 아니다                                                                                                                                       |

사람의 의미 검토는 `reviews.add`로 run 디렉터리의 `human-reviews.jsonl`에 남긴다. 검토자 이름이 필요하고 notebook 기본 실행은 아무 검토도 쓰지 않는다 — AI 세션이 사람 검토로 기록하지 않는다.

## 공개 자료 근거

`catalog/public-evidence.json`은 공개 비교 결과 · dataset · 평가 도구에서 확인한 사실(출처 URL · 확인일 · 버전 · Snapdone 적용 한계)과 추출 · 번역 후보 근거다. 공개 점수는 그 자료의 설정에서 나온 값이고 내부 Go 점수와 같은 축이 아니다. 버전이 같다고 확인되지 않은 후보는 "유사 후보 선정 근거"로만 쓴다. 실행 모델 ID는 notebook 후보 설정으로 받는다. `tests/test_public_evidence.py`가 구조를 고정한다.

## legacy: 평가 계약 분류(`image-classification`)

7개 category · `suggestedAction` · confidence를 내는 평가 계약 분류는 notebook 기본 흐름에 없다. 필요하면 같은 `runner`로 돌린다(fixture는 `sample-classification-boundaries`와 smoke 답):

```python
from snapdone_eval_lab import runner, tasks as t
from snapdone_eval_lab.datasets import load_dataset
from snapdone_eval_lab.research import RunPlan

cls = load_dataset("sample-classification-boundaries")
step = runner.image_step("classification", t.IMAGE_CLASSIFICATION, cls, sorted(cls.frame["id"]),
                         [runner.fixture_arm("smoke-cls", LAB / "fixtures/smoke/image-classification.json"),
                          runner.rule_arm("rule-always-other", t.constant_category_baseline())])
lab = runner.execute(runner.make_plan("lab-classification", "fixture", [step]), LAB / "out", RunPlan("…", "…"))
lab.replay(ROOT / "tools/evals/results")   # 또는 lab.replay_commands()를 터미널에서
```

Go가 채점한 run은 `artifacts.load_run`과 `analysis.confidence_buckets` · `threshold_sweep` · `high_confidence_wrong`으로 confidence 임계값 후보를 본다. 유형 판단에는 confidence가 없어 이 연구를 붙이지 않는다.

## 후보 비교

각 notebook의 "후보 비교" 셀이 `report.candidate_report`와 Go `compare`를 보인다.

- 같은 step의 후보끼리만 Go `compare`로 비교한다. Go가 dataset · selection · split · policy · label 계약 · 채점기를 대조하고, 다르면 비교 불가와 이유를 남긴다(종료 코드 0 · 3 · 4는 빌드한 CLI로 보존). 다른 run끼리는 `runner.comparability`로 입력 출처 · 전처리 · trial · 모드 · upstream까지 먼저 대조한다
- 값마다 출처: Go 정본(`go_quality`, replay는 지연을 재지 않음) · 연구 기록 관측(`observed_*`, `local-clock` · `provider-response`) · 추정(`cost`, `PRICES`의 공식 출처 · 기준일 · 통화로 계산) · 미측정. 단가가 없으면 비용은 비고 0으로 채우지 않는다
- 연쇄 행의 `upstream_*`는 저장된 02 run의 OCR 관측이다. 번역 행 값에 더하지 않고, E2E와 비용을 비교할 때 따로 합산한다
- `conclusion`은 실제 provider · Go 정본 · 사람 검토 dataset 조건이 모두 갖춰지기 전까지 "미정 — 추가 검증 필요"와 그 사유(Go `officialEligible` 사유 포함)다

## 로컬 dataset 등록

`python -m snapdone_eval_lab.register <listing.json>` — [`../README.md`](../README.md#로컬-dataset-등록). 예시 목록은 `templates/dataset-listing.example.json`(합성 영수증 두 장, 빈틈 출력 확인용).

## Notebook 정책

- 활성 notebook은 위 셋뿐이다. 출력을 지운 채 커밋한다(`outputs = []`, `execution_count = None`). 아니면 `pnpm eval:lab:test`가 실패한다
- 테스트는 notebook마다 새 kernel에서 기본 설정으로 두 번 실행하고, 읽기 모드 · dry-run으로 다시 연다. socket 연결을 막아 공급자 호출 0회를 확인한다(kernel IPC는 막지 않는다)
- 의존성은 notebook에 필요하고 표준 라이브러리나 pandas로 안 될 때만 더한다. 지금: `jupyterlab` · `ipykernel` · `pandas` · `matplotlib` · `anthropic`, dev: `pytest` · `nbformat` · `nbclient`. `scripts/render_fixtures.py`는 matplotlib이 함께 설치하는 Pillow를 쓴다
