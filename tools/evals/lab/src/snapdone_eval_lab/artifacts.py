"""Go의 정본 run 산출물(tools/evals/results/<runId>)을 연구용으로 읽는다. 분류 · 유형 판단 run의 case를 행으로 펼친다.

`cases.jsonl`에는 Go가 정한 정답 여부가 있다: run의 채점 정책 아래 `quality.outcome`과 그 check들.
"맞았나"가 필요한 연구는 다시 판정하지 않고 이 label을 읽는다. 전부 읽기 전용이고,
이 모듈은 run 디렉터리 아래에 아무것도 쓰지 않는다.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

NO_PREDICTION = "no-prediction"


@dataclass(frozen=True)
class Run:
    directory: Path
    # Go가 쓴 그대로의 metadata.json과 summary.json.
    metadata: dict
    summary: dict
    # cases.jsonl의 호출마다 한 행, pandas용으로 펼친 것
    cases: pd.DataFrame

    @property
    def run_id(self) -> str:
        return self.metadata["runId"]

    @property
    def policy(self) -> str:
        return self.metadata["policy"]["version"]


def load_run(directory: Path) -> Run:
    """run의 metadata · summary · cases. 정본 파일 셋 중 하나라도 없으면 예외를 낸다."""
    metadata = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))
    summary = json.loads((directory / "summary.json").read_text(encoding="utf-8"))
    lines = (directory / "cases.jsonl").read_text(encoding="utf-8").splitlines()
    cases = pd.DataFrame([_row(json.loads(line)) for line in lines if line.strip()])
    return Run(directory=directory, metadata=metadata, summary=summary, cases=cases)


def _measure(m: dict) -> float:
    """Go Measure를 float으로: 값이 없으면 NaN이라 열은 숫자로 남고 이유는 옆 열에 남는다."""
    return float(m["value"]) if m.get("availability") in ("measured", "partial") else float("nan")


def _row(case: dict) -> dict:
    prediction = (case.get("prediction") or {}).get("classification") or {}
    expected = case["expected"].get("classification") or {}
    checks = {check["name"]: check["outcome"] for check in case["quality"]["checks"]}
    error = case["execution"]["error"] or {}
    typed = (case.get("prediction") or {}).get("imageTyping") or {}
    return {
        "task": case["task"],
        "error_class": error.get("class"),
        "error_kind": error.get("kind"),
        "gold_image_type": (case["expected"].get("imageTyping") or {}).get("imageType"),
        "predicted_image_type": typed.get("imageType"),
        "image_type_check": checks.get("image-type"),
        "checks": checks,
        # Go case metric 그대로({availability, value, reason}). 값 없음을 0으로 바꾸지 않는다.
        "metrics": case["metrics"],
        "predicted_text": (case.get("prediction") or {}).get("text"),
        "predicted_fields": (case.get("prediction") or {}).get("fields"),
        "case_id": case["caseId"],
        "variant_id": case["variantId"],
        "trial": case["trial"],
        "status": case["execution"]["status"],
        # Go의 판정, 쓰인 그대로
        "outcome": case["quality"]["outcome"],
        "category_check": checks.get("category"),
        "action_check": checks.get("action-accepted"),
        "critical": checks.get("no-critical-error") == "failed",
        "predicted_category": prediction.get("category"),
        "predicted_action": prediction.get("suggestedAction"),
        "confidence": prediction.get("confidence") if prediction else None,
        "gold_category": expected.get("category"),
        "gold_forbidden": expected.get("forbiddenActions"),
        "duration_ms": _measure(case["durationMs"]),
        "duration_availability": case["durationMs"]["availability"],
        "input_tokens": _measure(case["usage"]["inputTokens"]),
        "output_tokens": _measure(case["usage"]["outputTokens"]),
        "carried_from": case.get("carriedFrom"),
    }


def variant_costs(summary: dict) -> pd.DataFrame:
    """Go summary에서 variant별 지연 시간 · 토큰 합계. 측정하지 않은 값은 이유를 함께 둔다."""
    rows = []
    for report in summary["variants"]:
        latency, usage = report["latency"]["completed"], report["cost"]["usage"]
        rows.append(
            {
                "variant_id": report["variant"]["id"],
                "completed": report["execution"]["completed"],
                "wire_calls": report["cost"]["wireCalls"],
                "median_ms": _measure(latency["medianMs"]),
                "p95_ms": _measure(latency["p95Ms"]),
                "latency_note": latency["medianMs"].get("reason") or latency.get("note"),
                "input_tokens": _measure(usage["inputTokens"]),
                "output_tokens": _measure(usage["outputTokens"]),
                "usage_note": usage["inputTokens"].get("reason"),
            }
        )
    return pd.DataFrame(rows)


def image_typing_quality(summary: dict, trial: int = 1) -> dict[str, pd.DataFrame]:
    """Go summary의 유형 판단 품질(variant마다): 실행 수 · 정확도와 분모 · 유형별 표 · 혼동행렬. Go가 계산한 값을 옮기기만 한다."""
    counts, types, confusion = [], [], []
    for report in summary["variants"]:
        quality = next(q for q in report["quality"] if q["trial"] == trial)["imageTyping"]
        variant = report["variant"]["id"]
        keys = ("selected", "attempted", "validPredictions", "contractErrors", "callFailures", "unsupported", "notRun", "correct")
        counts.append({"variant_id": variant, **{k: quality[k] for k in keys}, "accuracy": _measure(quality["accuracy"]), "answered_accuracy": _measure(quality["answeredAccuracy"]), "macro_f1": _measure(quality["macroF1"])})
        for label in quality["labels"]:
            t = quality["types"][label]
            types.append({"variant_id": variant, "image_type": label, "support": t["support"], "correct": t["correct"], "accuracy": _measure(t["accuracy"]), "predicted": t["predicted"], "precision": _measure(t["precision"]), "f1": _measure(t["f1"])})
        columns = [*quality["labels"], NO_PREDICTION]
        for gold in quality["labels"]:
            row = quality["confusion"].get(gold, {})
            confusion.append({"variant_id": variant, "gold": gold, **{c: row.get("__invalid__" if c == NO_PREDICTION else c, 0) for c in columns}})
        denominators = quality["denominators"]
    return {
        "counts": pd.DataFrame(counts),
        "types": pd.DataFrame(types),
        "confusion": pd.DataFrame(confusion).set_index(["variant_id", "gold"]) if confusion else pd.DataFrame(),
        "denominators": pd.DataFrame([{"rule": denominators}]) if counts else pd.DataFrame(),
    }


def shown(measure: dict) -> str:
    """Go Measure 하나를 글자로: 값이 있으면 숫자, 없으면 availability와 이유. 0으로 채우지 않는다."""
    if measure.get("availability") in ("measured", "partial"):
        return f"{measure['value']:.4f}" if isinstance(measure["value"], float) else str(measure["value"])
    return f"{measure['availability']} ({measure.get('reason') or ''})"


TEXT_CASE_METRICS = ("cer", "wer", "raw-exact-match", "normalized-exact-match", "field-accuracy", "important-field-recall")


def text_case_metrics(cases: pd.DataFrame) -> pd.DataFrame:
    """text-extraction run의 case별 Go metric과 check. OCR 지표와 field 지표를 다른 열에 둔다."""
    rows = []
    for r in cases.itertuples():
        row = {"variant_id": r.variant_id, "case_id": r.case_id, "status": r.status, "outcome": r.outcome,
               "ocr_check": r.checks.get("text-normalized-exact"), "fields_check": r.checks.get("fields-all-correct")}
        row.update({name: shown(r.metrics[name]) if name in r.metrics else "—" for name in TEXT_CASE_METRICS})
        rows.append(row)
    return pd.DataFrame(rows)


def text_quality(summary: dict, trial: int = 1) -> dict[str, pd.DataFrame]:
    """Go text 요약을 표로: OCR 지표 · field 지표 · field별 집계 · 전체 통과. Go 값을 옮기기만 한다."""
    ocr, fields, stats = [], [], []
    for report in summary["variants"]:
        q = next(item for item in report["quality"] if item["trial"] == trial)["text"]
        variant = report["variant"]["id"]
        ocr.append({"variant_id": variant, "selected": q["selected"], "predicted": q["predicted"], "not_run": q["notRun"],
                    "raw_exact_match": shown(q["rawExactMatchRate"]), "normalized_exact_match": shown(q["normalizedExactMatchRate"]),
                    "corpus_cer": shown(q["corpusCer"]), "mean_case_cer": shown(q["meanCaseCer"]),
                    "corpus_wer": shown(q["corpusWer"]), "mean_case_wer": shown(q["meanCaseWer"]),
                    "empty_references": q["emptyReferences"], "hallucinated_chars": q["hallucinatedChars"],
                    "ocr_and_fields_pass_rate(text-pass-v1)": shown(q["passRate"])})
        fields.append({"variant_id": variant, "cases_with_fields": q["casesWithFields"], "fields": q["fields"], "correct": q["correctFields"],
                       "field_accuracy(expected fields only)": shown(q["fieldAccuracy"]), "important_field_recall": shown(q["importantFieldRecall"])})
        for st in q.get("fieldStats", []):
            stats.append({"variant_id": variant, "field": st["id"], "support": st["support"], "important": st["important"], "evaluated": st["evaluated"],
                          "correct": st["correct"], "wrong": st["wrong"], "missing": st["missing"], "accuracy": shown(st["accuracy"])})
    return {"ocr": pd.DataFrame(ocr), "fields": pd.DataFrame(fields), "field_stats": pd.DataFrame(stats)}


TRANSLATION_CASE_METRICS = ("raw-exact-match", "normalized-exact-match", "critical-span-recall", "language-metadata-match", "semantic-similarity")


def translation_case_metrics(cases: pd.DataFrame) -> pd.DataFrame:
    """translation run의 case별 Go metric. 값 없음은 availability와 이유로 남는다."""
    rows = []
    for r in cases.itertuples():
        row = {"variant_id": r.variant_id, "case_id": r.case_id, "status": r.status, "outcome": r.outcome, "predicted_text": r.predicted_text}
        row.update({name: shown(r.metrics[name]) if name in r.metrics else "—" for name in TRANSLATION_CASE_METRICS})
        rows.append(row)
    return pd.DataFrame(rows)


def translation_quality(summary: dict, trial: int = 1) -> pd.DataFrame:
    """Go 번역 요약. reference 일치는 진단값이고, 언어 metadata는 출력이 선언한 언어(감지가 아님)다. Go 값을 옮기기만 한다."""
    rows = []
    for report in summary["variants"]:
        q = next(item for item in report["quality"] if item["trial"] == trial)["translation"]
        rows.append({
            "variant_id": report["variant"]["id"], "policy": q["policy"]["version"], "scored": q["scored"],
            "selected": q["selected"], "predicted": q["predicted"], "not_run": q["notRun"],
            "raw_reference_match": shown(q["rawExactMatchRate"]), "normalized_reference_match": shown(q["normalizedExactMatchRate"]),
            "critical_span_recall": shown(q["criticalSpanRecall"]), "declared_language_match(metadata)": shown(q["languageMetadataRate"]),
            "pass_rate": shown(q["passRate"]), "semantic_similarity": shown(q["semanticSimilarity"]),
            "bleu": shown(q["bleu"]), "chrf": shown(q["chrf"]), "judge": shown(q["judge"]),
        })
    return pd.DataFrame(rows)
