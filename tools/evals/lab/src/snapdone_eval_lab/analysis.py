"""실험의 원시 답에 대한 RESEARCH-ONLY DIAGNOSTICS(연구 전용 진단).

여기 모든 숫자는 다음 지시문이나 모델을 고르기 위한 진단이다. 어느 것도 공식이 아니다: 정식 pass/fail · accuracy ·
F1 · 채점 대상 여부 · gate는 `pnpm eval replay` 뒤 Go가 자기 채점 정책과 분모로 낸다.
열 이름에 `research_`를 붙여 notebook이 둘을 헷갈리지 않게 한다.
"""

from __future__ import annotations

import difflib

import pandas as pd

from .datasets import Dataset
from .experiments import Experiment


def results_frame(experiment: Experiment, dataset: Dataset) -> pd.DataFrame:
    """case마다 한 행: dataset의 정답 label 옆에 원시 답과 디코딩한 예측."""
    gold = dataset.frame.set_index("id")
    rows = []
    for r in experiment.results:
        g = gold.loc[r.case_id]
        p = r.prediction or {}
        rows.append(
            {
                "case_id": r.case_id,
                "gold_category": g["category"],
                "gold_actions": g["acceptable_actions"],
                "gold_forbidden": g["forbidden_actions"],
                "predicted_category": p.get("category"),
                "predicted_action": p.get("suggestedAction"),
                "confidence": p.get("confidence"),
                "fact_count": len(p.get("facts", [])) if p else None,
                "usable": r.problem is None,
                "problem": r.problem,
                "answered_model": r.raw.answered_model,
                "stop_reason": r.raw.stop_reason,
                "input_tokens": r.raw.input_tokens,
                "output_tokens": r.raw.output_tokens,
                "elapsed_ms": r.raw.elapsed_ms,
                "raw_text": r.raw.text,
            }
        )
    return pd.DataFrame(rows)


def distribution(frame: pd.DataFrame, column: str) -> pd.Series:
    """열 하나의 값별 개수. 빈 값도 한 행으로 보인다."""
    return frame[column].value_counts(dropna=False)


def failures(frame: pd.DataFrame) -> pd.DataFrame:
    """쓸 수 있는 예측이 없는 case와 그 이유."""
    return frame.loc[~frame["usable"], ["case_id", "problem", "stop_reason", "raw_text"]]


def high_confidence(frame: pd.DataFrame) -> pd.DataFrame:
    """제품이 묻지 않고 실행할 답: confidence가 high이고 action이 none이 아니다."""
    return frame[(frame["confidence"] == "high") & (frame["predicted_action"] != "none")]


def slice_by(frame: pd.DataFrame, column: str) -> pd.DataFrame:
    """RESEARCH-ONLY DIAGNOSTIC: 슬라이스별 쓸 수 있는 답 수와 정답 category 일치 수."""
    matched = (frame["predicted_category"] == frame["gold_category"]).rename("research_category_match")
    grouped = pd.concat([frame[[column, "usable"]], matched], axis=1).groupby(column, dropna=False)
    out = grouped.agg(cases=("usable", "size"), usable=("usable", "sum"), research_category_match=("research_category_match", "sum"))
    out["research_category_match_rate"] = out["research_category_match"] / out["cases"]
    return out


def confusion_table(frame: pd.DataFrame) -> pd.DataFrame:
    """RESEARCH-ONLY DIAGNOSTIC: 정답 category × 예측 category. 쓸 수 없는 답은 `no-prediction` 아래."""
    predicted = frame["predicted_category"].where(frame["usable"], "no-prediction")
    return pd.crosstab(frame["gold_category"], predicted, rownames=["gold"], colnames=["predicted"])


# ---- Go가 채점한 case로 하는 gate 연구 (artifacts.load_run) ----------------------------------------------------
# 정본 run의 `cases` frame을 받는다. "맞음"은 run 정책 아래 Go의 `quality.outcome == "passed"`이고
# Python은 다시 판정하지 않는다. 모든 출력은 RESEARCH CANDIDATE(연구 후보)이지 gate가 아니다.

CONFIDENCE_LEVELS = ("high", "medium", "low")


def confidence_buckets(cases: pd.DataFrame) -> pd.DataFrame:
    """RESEARCH-ONLY DIAGNOSTIC: confidence 수준별 case 수 · Go가 통과시킨 수 · precision · coverage.

    예측이 없는 case(failed · timed-out · not-run)는 `no-prediction` 칸으로 모아 빠지는 것이 없다.
    """
    level = cases["confidence"].fillna("no-prediction")
    grouped = pd.DataFrame({"level": level, "passed": cases["outcome"] == "passed", "failed": cases["outcome"] == "failed"}).groupby("level")
    out = grouped.agg(cases=("passed", "size"), passed=("passed", "sum"), failed=("failed", "sum"))
    out["research_precision"] = out["passed"] / out["cases"]
    out["research_coverage"] = out["cases"] / len(cases) if len(cases) else float("nan")
    order = [l for l in (*CONFIDENCE_LEVELS, "no-prediction") if l in out.index]
    return out.loc[order]


def threshold_sweep(cases: pd.DataFrame, levels: tuple[str, ...] = CONFIDENCE_LEVELS) -> pd.DataFrame:
    """RESEARCH-ONLY DIAGNOSTIC: X마다 "confidence가 X 이상이면 묻지 않고 실행"을 모의한다.

    confidence가 임계값 이상이고 action이 `none`이 아니면 자동 실행이고, 나머지는 넘긴다(사용자에게, 또는 계단식의
    두 번째 모델에게). precision은 자동 실행 case 중 Go가 통과시킨 비율이다. 예측이 없는 case는 자동 실행하지 않는다.
    """
    total = len(cases)
    rows = []
    for i, threshold in enumerate(levels):
        accepted = set(levels[: i + 1])
        auto = cases["confidence"].isin(accepted) & (cases["predicted_action"] != "none") & cases["predicted_action"].notna()
        auto_cases = cases[auto]
        wrong = auto_cases["outcome"] == "failed"
        rows.append(
            {
                "research_threshold": f">= {threshold}",
                "accepted_levels": "+".join(sorted(accepted, key=levels.index)),
                "auto_run": int(auto.sum()),
                "research_coverage": auto.sum() / total if total else float("nan"),
                "research_precision": (auto_cases["outcome"] == "passed").sum() / len(auto_cases) if len(auto_cases) else float("nan"),
                "auto_wrong": int(wrong.sum()),
                "auto_critical": int(auto_cases["critical"].sum()),
                "escalated": int(total - auto.sum()),
                "research_escalation_rate": (total - auto.sum()) / total if total else float("nan"),
            }
        )
    return pd.DataFrame(rows).set_index("research_threshold")


def high_confidence_wrong(cases: pd.DataFrame) -> pd.DataFrame:
    """high confidence로 답했는데 Go가 failed로 채점한 case: 제품이 묻지 않고 실행했을 것."""
    hit = (cases["confidence"] == "high") & (cases["outcome"] == "failed")
    return cases.loc[hit, ["case_id", "variant_id", "gold_category", "predicted_category", "predicted_action", "category_check", "action_check", "critical"]]


def research_category_match_rate(frame: pd.DataFrame) -> float:
    """RESEARCH-ONLY DIAGNOSTIC: 고른 case 중 예측 category가 정답 category와 같은 비율.

    쓸 수 없는 답은 Go의 분모처럼 틀린 것으로 센다. 그래도 Go의 accuracy가 아니다: 채점 정책도, action · 금지 action
    검사도, 채점 대상 여부도 없다. 정식 숫자는 replay로 낸다.
    """
    if frame.empty:
        return float("nan")
    return float((frame["predicted_category"] == frame["gold_category"]).sum() / len(frame))


# ---- 연구 기록(runner.LabRun.records)으로 하는 진단 ------------------------------------------------------------


def output_value(records: pd.DataFrame, key: str) -> pd.Series:
    """기록의 디코딩한 답에서 값 하나. 계약 밖 답도 원래 값으로 보이고, 답이 없으면 빈 값이다."""
    return records["output"].map(lambda o: o.get(key) if isinstance(o, dict) else None)


def with_gold(records: pd.DataFrame, dataset_frame: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    """기록 옆에 dataset의 정답 열을 붙인다. 기록에 없는 case는 붙이지 않는다."""
    gold = dataset_frame.reindex(columns=["id", *columns]).rename(columns={"id": "case_id"})
    return records.merge(gold, on="case_id", how="left")


def label_table(frame: pd.DataFrame, gold: str, answer: str) -> pd.DataFrame:
    """RESEARCH-ONLY DIAGNOSTIC: 정답 × 답. 답이 없는 행은 `(상태)` 칸으로 남아 빠지는 것이 없다."""
    if frame.empty:
        return pd.DataFrame()
    shown = frame[answer].where(frame[answer].notna(), "(" + frame["state"].astype(str) + ")")
    return pd.crosstab(frame[gold].fillna("(no gold)"), shown, rownames=["gold"], colnames=["answer"])


def text_diff(gold: str, answer: str, names: tuple[str, str] = ("gold", "answer")) -> str:
    """두 글의 줄 단위 차이. 같으면 빈 문자열이다. 점수가 아니다."""
    return "\n".join(difflib.unified_diff(gold.splitlines(), answer.splitlines(), *names, lineterm=""))


def states_by_tag(records: pd.DataFrame, dataset_frame: pd.DataFrame) -> pd.DataFrame:
    """RESEARCH-ONLY DIAGNOSTIC: `이름:값` 태그(언어 · 레이아웃 · 경계)별 상태 수."""
    if records.empty:
        return pd.DataFrame()
    tags = dataset_frame.reindex(columns=["id", "tags"]).rename(columns={"id": "case_id"})
    frame = records.merge(tags, on="case_id").explode("tags")
    frame = frame[frame["tags"].str.contains(":", na=False)]
    if frame.empty:
        return pd.DataFrame()
    return frame.pivot_table(index="tags", columns="state", values="case_id", aggfunc="count", fill_value=0)


RECEIPT_COLUMNS = ["candidate", "case_id", "trial", "field", "value", "candidates", "resolved"]


def receipt_fields(records: pd.DataFrame) -> pd.DataFrame:
    """답한 영수증 필드를 필드마다 한 행으로. 계약 밖 답은 여기 없고 실패 표에 있다."""
    rows = []
    for r in records.itertuples():
        fields = r.output.get("receipt") if isinstance(r.output, dict) else None
        for name, field in (fields or {}).items():
            rows.append({"candidate": r.candidate, "case_id": r.case_id, "trial": r.trial, "field": name, **field})
    return pd.DataFrame(rows, columns=RECEIPT_COLUMNS)


TRANSLATION_COLUMNS = ["candidate", "case_id", "trial", "input", "state", "gold_case", "source_text", "answer", "references", "critical_spans", "problem"]


def translation_rows(records: pd.DataFrame, translation_cases: list[dict]) -> pd.DataFrame:
    """번역 답 옆에 gold 원문 · reference · 중요 구간. 연쇄 기록은 `gold.caseId`로 짝을 찾는다. 보기용이고 점수가 아니다."""
    by_id = {c["id"]: c for c in translation_cases}
    rows = []
    for r in records.itertuples():
        gold_id = r.gold["caseId"] if isinstance(r.gold, dict) else r.case_id
        case = by_id.get(gold_id, {})
        expected = case.get("expected", {}).get("translation", {})
        rows.append({
            "candidate": r.candidate, "case_id": r.case_id, "trial": r.trial, "input": r.input, "state": r.state, "gold_case": gold_id,
            "source_text": case.get("input", {}).get("text", {}).get("sourceText"),
            "answer": r.output.get("text") if isinstance(r.output, dict) and r.state == "answered" else None,
            "references": list(expected.get("references", [])),
            "critical_spans": expected.get("criticalSpans", []),
            "problem": r.problem,
        })
    return pd.DataFrame(rows, columns=TRANSLATION_COLUMNS)


# ---- OCR · 필드 사례 진단. 판정이 아니다 — 점수와 pass는 Go(text-pass-v1)가 낸다 ----------------------------------

ALIGNMENT_COLUMNS = ["op", "gold", "answer"]


def char_alignment(gold: str, answer: str) -> pd.DataFrame:
    """정답과 답의 문자 단위 차이: 누락(delete) · 추가(insert) · 치환(replace). 같은 구간은 빼고, 정규화하지 않은 원문 그대로 본다."""
    matcher = difflib.SequenceMatcher(a=gold, b=answer, autojunk=False)
    rows = [{"op": op, "gold": gold[i1:i2], "answer": answer[j1:j2]} for op, i1, i2, j1, j2 in matcher.get_opcodes() if op != "equal"]
    return pd.DataFrame(rows, columns=ALIGNMENT_COLUMNS)


def reading_order(gold: str, answer: str) -> str:
    """줄 단위 읽기 순서 진단: same(순서까지 같음) · reordered(같은 줄들이 다른 순서) · different(줄 내용이 다름)."""
    gold_lines, answer_lines = [line.strip() for line in gold.splitlines()], [line.strip() for line in answer.splitlines()]
    if gold_lines == answer_lines:
        return "same"
    if sorted(gold_lines) == sorted(answer_lines):
        return "reordered"
    return "different"


FIELD_DIAGNOSTIC_COLUMNS = ["candidate", "case_id", "trial", "field", "product_field", "in_contract", "accepted", "answer", "resolved", "candidates"]


def field_diagnostics(records: pd.DataFrame, dataset_cases: list[dict], field_ids: dict[str, str]) -> pd.DataFrame:
    """답한 필드와 정답 계약을 나란히 둔다. `in_contract`가 거짓인데 값이 있으면 정답 계약에 없는 초과 필드(값 생성 의심)다.

    정답 계약이 완전한지(인쇄되지 않은 값이 빠짐없이 '없음'으로 적혔는지)는 dataset이 보장하지 않으므로 FP로 세지 않는다.
    """
    contract = {c["id"]: {f["id"]: f["acceptedValues"] for f in c["expected"].get("textExtraction", {}).get("fields", [])} for c in dataset_cases}
    rows = []
    for r in records.itertuples():
        receipt = r.output.get("receipt") if isinstance(r.output, dict) else None
        if not receipt:
            continue
        for product_name, field in receipt.items():
            field_id = field_ids[product_name]
            accepted = contract.get(r.case_id, {}).get(field_id)
            rows.append({
                "candidate": r.candidate, "case_id": r.case_id, "trial": r.trial, "field": field_id, "product_field": product_name,
                "in_contract": accepted is not None, "accepted": accepted, "answer": field["value"], "resolved": field["resolved"], "candidates": field["candidates"],
            })
    return pd.DataFrame(rows, columns=FIELD_DIAGNOSTIC_COLUMNS)


def extra_fields(diagnostics: pd.DataFrame) -> pd.DataFrame:
    """정답 계약에 없는 필드에 값을 낸 행. Go 점수에 들어가지 않는 사례별 진단이다."""
    return diagnostics[~diagnostics["in_contract"].astype(bool) & diagnostics["answer"].notna()]


CHAIN_COLUMNS = ["candidate", "case_id", "trial", "state", "problem", "upstream_run", "upstream_state", "gold_case", "ocr_text", "gold_source", "ocr_equals_gold_source", "translation", "references"]


def chain_rows(records: pd.DataFrame, translation_cases: list[dict]) -> pd.DataFrame:
    """RESEARCH-ONLY DIAGNOSTIC: 연쇄(OCR 출력 → 번역) 한 행씩. 실제 OCR 원문을 gold 원문 옆에 두어 OCR 오류가 번역 앞에서 보이게 한다.

    gold 원문 번역 점수(Go translation replay)에 합치지 않는다. `ocr_equals_gold_source`는 글자 그대로 같은지일 뿐이다.
    """
    by_id = {c["id"]: c for c in translation_cases}
    rows = []
    for r in records.itertuples():
        up = r.upstream if isinstance(r.upstream, dict) else {}
        gold_id = r.gold["caseId"] if isinstance(r.gold, dict) else None
        case = by_id.get(gold_id, {})
        source = case.get("input", {}).get("text", {}).get("sourceText")
        ocr_text = up.get("text")
        rows.append({
            "candidate": r.candidate, "case_id": r.case_id, "trial": r.trial, "state": r.state, "problem": r.problem,
            "upstream_run": up.get("runId"), "upstream_state": up.get("state"), "gold_case": gold_id,
            "ocr_text": ocr_text, "gold_source": source, "ocr_equals_gold_source": (ocr_text == source) if ocr_text is not None and source is not None else None,
            "translation": r.output.get("text") if isinstance(r.output, dict) and r.state == "answered" else None,
            "references": list(case.get("expected", {}).get("translation", {}).get("references", [])),
        })
    return pd.DataFrame(rows, columns=CHAIN_COLUMNS)
