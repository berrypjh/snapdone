"""후보 비교 보고: 품질(Go) · 실행 coverage · 실패 유형 · 관측 지연 · token · 비용을 후보마다 한 행으로. RESEARCH-ONLY.

값마다 출처를 붙인다 — Go 정본(`go:`), 연구 기록의 관측(`observed`), 주어진 단가로 계산한 추정(`estimated`), 미측정.
가격표는 코드에 두지 않는다. 단가는 호출하는 사람이 공식 출처 · 기준일 · 통화와 함께 넘기고, 없으면 비용은 미측정이다(0원 아님).
연쇄의 upstream OCR 관측은 그 run을 다시 읽어 따로 둔다(다시 부르지 않고, 번역 행의 값에 더하지 않는다).
결론은 Go 정본 · 실제 provider · 사람 검토 dataset 조건을 모두 채우기 전까지 "미정 — 추가 검증 필요"다.
"""

from __future__ import annotations

import json
import re
import statistics
from pathlib import Path
from typing import Any

import pandas as pd

from .research import CaseRecord
from .runner import LabRun, load

PRICE_KEYS = {"inputPerMTok", "outputPerMTok", "currency", "source", "asOf"}


def check_prices(prices: dict[str, dict[str, Any]]) -> None:
    """단가 표 모양: 요청 모델 id → 백만 token당 입력 · 출력 단가 · 통화 · 공식 출처 URL · 기준일(YYYY-MM-DD)."""
    for model, price in prices.items():
        missing = PRICE_KEYS - set(price)
        if missing:
            raise ValueError(f"price for {model} lacks {sorted(missing)}")
        if not str(price["source"]).startswith("https://") or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(price["asOf"])):
            raise ValueError(f"price for {model} needs an https source and an asOf date")


def _observed(records: list[CaseRecord]) -> dict[str, Any]:
    elapsed = [r.elapsed_ms for r in records if r.elapsed_source == "local-clock" and r.elapsed_ms is not None]
    known = [r for r in records if r.usage_source == "provider-response"]
    called = [r for r in records if r.state in ("answered", "contract-error", "call-failed")]
    return {
        "latency_ms_median": statistics.median(elapsed) if elapsed else None, "latency_n": len(elapsed),
        "input_tokens": sum(r.input_tokens or 0 for r in known) if known else None, "output_tokens": sum(r.output_tokens or 0 for r in known) if known else None,
        "usage_known": len(known), "usage_unknown": len(called) - len(known),
    }


def _cost(obs: dict[str, Any], model: str | None, prices: dict[str, dict[str, Any]]) -> tuple[float | None, str]:
    price = prices.get(model or "")
    if price is None:
        return None, "미측정 — 단가 없음"
    if obs["usage_known"] == 0:
        return None, "미측정 — 관측된 usage 없음"
    amount = (obs["input_tokens"] * price["inputPerMTok"] + obs["output_tokens"] * price["outputPerMTok"]) / 1_000_000
    partial = f", usage 없는 호출 {obs['usage_unknown']}건 제외" if obs["usage_unknown"] else ""
    return amount, f"추정 {price['currency']} — 관측 token × 단가({price['source']}, 기준일 {price['asOf']}){partial}"


def _failures(records: list[CaseRecord]) -> str:
    counts: dict[str, int] = {}
    for r in records:
        if r.state != "answered":
            key = f"{r.state}: {r.problem}"
            counts[key] = counts.get(key, 0) + 1
    return "; ".join(f"{k} ×{v}" for k, v in sorted(counts.items()))


def _go_quality(task: str, summary: dict) -> str:
    q = summary["variants"][0]["quality"][0]
    show = lambda m: f"{m['value']:.4f}" if m.get("availability") in ("measured", "partial") else f"{m['availability']}"
    if task == "image-typing":
        q = q["imageTyping"]
        return f"accuracy {show(q['accuracy'])} ({q['correct']}/{q['selected']}) · macro F1 {show(q['macroF1'])}"
    if task in ("text-extraction", "text-extraction-fields", "extract-and-translate"):
        q = q["text"]
        return f"normalized EM {show(q['normalizedExactMatchRate'])} · corpus CER {show(q['corpusCer'])} · field accuracy {show(q['fieldAccuracy'])} · pass {show(q['passRate'])}"
    if task == "translation":
        q = q["translation"]
        return f"span recall {show(q['criticalSpanRecall'])} · normalized ref match {show(q['normalizedExactMatchRate'])} · pass {show(q['passRate'])}"
    return "—"


def _conclusion(mode: str, source: str, summary: dict | None, research_only: bool) -> str:
    reasons = []
    if mode != "provider" or source != "provider":
        reasons.append("모델 실측 아님(" + source + ")")
    if research_only:
        reasons.append("연구 전용 조건 — Go 정본 점수가 없다")
    elif summary is None:
        reasons.append("Go 미채점")
    else:
        reasons += [r for r in summary.get("reasons", [])]
    return "미정 — 추가 검증 필요: " + " · ".join(reasons) if reasons else "판단 가능(사람이 결정)"


def candidate_report(lab: LabRun, results: Path, *, prices: dict[str, dict[str, Any]] | None = None) -> pd.DataFrame:
    """후보마다 한 행. 다른 step의 행끼리는 조건이 달라 우열을 비교하지 않는다(`runner.comparability`)."""
    prices = prices or {}
    check_prices(prices)
    steps = {s["name"]: s for s in lab.plan["steps"]}
    rows = []
    for run in lab.runs:
        step = steps[run.step]
        candidate = next(c for c in step["candidates"] if c["id"] == run.candidate)
        summary_path = results / run.run_id / "summary.json"
        summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else None
        obs = _observed(run.records)
        cost, cost_note = _cost(obs, candidate.get("requestedModel"), prices)
        source = "provider" if candidate.get("provider") else candidate["kind"]
        row = {
            "step": run.step, "candidate": run.candidate, "source": source, "requested_model": candidate.get("requestedModel"),
            "records": len(run.records), **{s: sum(r.state == s for r in run.records) for s in ("answered", "contract-error", "call-failed", "not-run")},
            "failures": _failures(run.records),
            "go_quality": _go_quality(run.task, summary) if summary else ("research-only" if step.get("upstream") else "미채점"),
            "official_eligible": summary["officialEligible"] if summary else None,
            **{f"observed_{k}": v for k, v in obs.items()}, "go_latency": "replay는 지연을 재지 않음" if summary and summary["mode"] == "replay" else None,
            "cost": cost, "cost_basis": cost_note,
            **_upstream(step, prices),
            "conclusion": _conclusion(lab.plan["mode"], source, summary, bool(step.get("upstream"))),
        }
        rows.append(row)
    return pd.DataFrame(rows)


def _upstream(step: dict[str, Any], prices: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """연쇄 step의 upstream OCR 관측. 저장된 run을 읽기만 하고, 번역 행의 값과 합치지 않는다."""
    up = step.get("upstream") or {}
    if not up.get("runId") or not up.get("out"):
        return {"upstream_run": up.get("runId"), "upstream_observed": None, "upstream_cost": None, "upstream_cost_basis": None}
    upstream = load(Path(up["out"]), up["runId"])
    candidate = next(c for s in upstream.plan["steps"] if s["name"] == up["step"] for c in s["candidates"] if c["id"] == up["candidate"])
    obs = _observed(upstream.records_of(up["step"], up["candidate"]))
    cost, note = _cost(obs, candidate.get("requestedModel"), prices)
    return {"upstream_run": up["runId"], "upstream_observed": obs, "upstream_cost": cost, "upstream_cost_basis": "과거 OCR run(별도 합산): " + note}
