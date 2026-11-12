"""보조 연구 지표(선택 기능): SacreBLEU chrF와 COMET을 감싸 실행하고 별도 파일로 저장한다. RESEARCH-ONLY.

정본 채점 · 비교 · gate · `tools/evals/results`는 Go가 가진다. 이 모듈은 그 밖에서 연구 run 디렉터리(`OUT/<runId>/`)에
`<candidateRunId>.aux-<metric>.json`(schema `snapdone-lab-aux-metrics/v1`)만 쓴다. replay 기록 · Go summary · gate에 들어가지 않고,
Go의 BLEU · chrF · semantic similarity `unsupported` 값을 바꾸지 않는다.

- chrF(SacreBLEU) — 문자 n-gram 표면 일치. corpus 점수와 문장 점수 평균은 다른 값이고 따로 기록한다.
- COMET(Unbabel) — 학습된 모델이 원문 · 번역 · reference로 낸 품질 추정. 확률이나 정답 여부가 아니고 제품 채택 판정에 쓰지 않는다.

패키지와 checkpoint는 이 lab의 기본 의존성이 아니다. 없으면 실행하지 않고 상태(not-installed · not-measured)와 필요한 조건을
기록한다. 설치는 저장소의 의존성 승인 절차를 따른다. COMET checkpoint는 경로를 주거나 `allow_download=True`일 때만 받는다.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from .research import CaseRecord, text_hash, write_new

SCHEMA = "snapdone-lab-aux-metrics/v1"
METRICS = ("chrf", "comet")
STATES = ("measured", "disabled", "not-installed", "not-measured", "failed", "no-cases")
PACKAGES = {"chrf": ("sacrebleu", "sacrebleu"), "comet": ("comet", "unbabel-comet")}
DEFAULT_INPUTS = ("gold-text",)
COMET_DEFAULT_MODEL = "Unbabel/wmt22-comet-da"


@dataclass(frozen=True)
class AuxConfig:
    """보조 지표 하나의 실행 설정. 기본은 꺼져 있다."""

    metric: str
    enabled: bool = False
    # 이 입력 출처(research.INPUTS)의 기록만 채점한다. 기본은 확정 원문 번역(gold-text)뿐이다.
    inputs: tuple[str, ...] = DEFAULT_INPUTS
    comet_model: str = COMET_DEFAULT_MODEL
    # 이미 받은 COMET checkpoint(.ckpt) 경로. 없고 allow_download가 거짓이면 측정하지 않는다.
    comet_checkpoint: Path | None = None
    allow_download: bool = False
    batch_size: int = 8
    gpus: int = 0

    def __post_init__(self) -> None:
        if self.metric not in METRICS:
            raise ValueError(f"metric {self.metric!r} is not one of {METRICS}")


def installed(metric: str) -> bool:
    return importlib.util.find_spec(PACKAGES[metric][0]) is not None


def _version(metric: str) -> str | None:
    try:
        return importlib.metadata.version(PACKAGES[metric][1])
    except importlib.metadata.PackageNotFoundError:
        return None


def score_records(
    records: list[CaseRecord], translation_cases: list[dict], config: AuxConfig, *, run_id: str, step: str, candidate: str, candidate_run_id: str,
) -> dict[str, Any]:
    """후보 run 하나의 기록에 보조 지표를 매긴 결과(파일 내용). 측정하지 못하면 상태와 이유만 담는다."""
    by_id = {c["id"]: c for c in translation_cases}
    chosen = [r for r in records if r.input in config.inputs]
    rows = [_case_row(r, by_id) for r in chosen]
    payload: dict[str, Any] = {
        "schema": SCHEMA, "runId": run_id, "step": step, "candidate": candidate, "candidateRunId": candidate_run_id,
        "createdAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": "research-only: not a Go score, not in replay, summary, or gate",
        "metric": _metric_info(config), "inputs": list(config.inputs), "referenceRule": _reference_rule(config.metric),
        "coverage": _coverage(records, chosen, rows), "cases": rows, "state": None, "reason": None, "corpus": None,
    }
    scorable = [row for row in rows if row["eligible"]]
    state, reason = _precondition(config, scorable)
    if state is None:
        try:
            _measure(config, scorable, payload)
            state = "measured"
        except Exception as error:  # 백엔드 실패는 상태로 남기고 원문 오류는 쓰지 않는다.
            state, reason = "failed", f"{type(error).__name__} from the {config.metric} backend"
    payload["state"], payload["reason"] = state, reason
    payload["coverage"]["scored"] = sum(row["score"] is not None for row in rows)
    for row in rows:
        row.pop("_hypothesis", None), row.pop("_references", None), row.pop("_source", None)
    return payload


def _case_row(r: CaseRecord, by_id: dict[str, dict]) -> dict[str, Any]:
    gold_id = r.gold["caseId"] if r.gold else r.case_id
    case = by_id.get(gold_id)
    references = list(case["expected"]["translation"]["references"]) if case else []
    hypothesis = r.output.get("text") if r.state == "answered" and r.output else None
    reason = None if hypothesis is not None and references else ("no gold references" if not references else f"record is {r.state}")
    return {
        "caseId": r.case_id, "goldCaseId": gold_id if case else None, "trial": r.trial, "state": r.state, "eligible": reason is None,
        "inputSha256": r.input_sha256, "outputSha256": text_hash(hypothesis) if hypothesis is not None else None,
        "referenceSha256": [text_hash(ref) for ref in references], "score": None, "reason": reason,
        "_hypothesis": hypothesis, "_references": references, "_source": case["input"]["text"]["sourceText"] if case else None,
    }


def _coverage(records: list[CaseRecord], chosen: list[CaseRecord], rows: list[dict]) -> dict[str, int]:
    return {
        "records": len(records), "selectedInputs": len(chosen), "answered": sum(r.state == "answered" for r in chosen),
        "contractErrors": sum(r.state == "contract-error" for r in chosen), "callFailed": sum(r.state == "call-failed" for r in chosen),
        "notRun": sum(r.state == "not-run" for r in chosen), "eligible": sum(row["eligible"] for row in rows), "scored": 0,
    }


def _metric_info(config: AuxConfig) -> dict[str, Any]:
    info: dict[str, Any] = {"name": config.metric, "package": PACKAGES[config.metric][1], "version": _version(config.metric)}
    if config.metric == "chrf":
        info.update(kind="surface character n-gram F-score", parameters={"char_order": 6, "word_order": 0, "beta": 2}, signature=None)
    else:
        info.update(kind="learned quality estimate (not a probability, not an acceptance decision)", model=config.comet_model,
                    checkpoint=str(config.comet_checkpoint) if config.comet_checkpoint else None, allowDownload=config.allow_download)
    return info


def _reference_rule(metric: str) -> str:
    if metric == "chrf":
        return "all approved references of the gold case (multi-reference); cases with fewer references are padded with None (nrefs:var)"
    return "first approved reference of the gold case (references[0]); COMET takes one reference per segment"


def _precondition(config: AuxConfig, scorable: list[dict]) -> tuple[str | None, str | None]:
    if not config.enabled:
        return "disabled", f"{config.metric} is off; set enabled=True to run it"
    if not installed(config.metric):
        return "not-installed", f"package {PACKAGES[config.metric][1]} is not installed; adding it needs dependency approval (uv add --group aux {PACKAGES[config.metric][1]})"
    if config.metric == "comet" and config.comet_checkpoint is None and not config.allow_download:
        return "not-measured", f"no COMET checkpoint path and download is off; give comet_checkpoint or allow_download=True for {config.comet_model}"
    if not scorable:
        return "no-cases", "no answered record with gold references in the selected inputs"
    return None, None


def _measure(config: AuxConfig, rows: list[dict], payload: dict[str, Any]) -> None:
    if config.metric == "chrf":
        _chrf(rows, payload)
    else:
        _comet(config, rows, payload)


def _chrf(rows: list[dict], payload: dict[str, Any]) -> None:
    from sacrebleu.metrics import CHRF

    chrf = CHRF()
    for row in rows:
        row["score"] = chrf.sentence_score(row["_hypothesis"], row["_references"]).score
    width = max(len(row["_references"]) for row in rows)
    reference_sets = [[row["_references"][i] if i < len(row["_references"]) else None for row in rows] for i in range(width)]
    corpus = chrf.corpus_score([row["_hypothesis"] for row in rows], reference_sets)
    payload["metric"]["signature"] = str(chrf.get_signature())
    scores = [row["score"] for row in rows]
    payload["corpus"] = {"corpusScore": corpus.score, "sentenceMean": sum(scores) / len(scores), "n": len(scores),
                         "note": "corpusScore is chrF over pooled statistics; sentenceMean is the mean of sentence chrF — different numbers"}


def _comet(config: AuxConfig, rows: list[dict], payload: dict[str, Any]) -> None:
    from comet import download_model, load_from_checkpoint

    path = str(config.comet_checkpoint) if config.comet_checkpoint else download_model(config.comet_model)
    model = load_from_checkpoint(path)
    data = [{"src": row["_source"], "mt": row["_hypothesis"], "ref": row["_references"][0]} for row in rows]
    output = model.predict(data, batch_size=config.batch_size, gpus=config.gpus)
    for row, score in zip(rows, output.scores):
        row["score"] = float(score)
    payload["metric"]["checkpoint"] = path
    payload["corpus"] = {"systemScore": float(output.system_score), "n": len(rows), "note": "system_score as returned by COMET model.predict"}


def write(directory: Path, payload: dict[str, Any]) -> Path:
    """연구 run 디렉터리에 새 파일로 쓴다. 같은 이름이 있으면 -2, -3 …을 붙이고 덮어쓰지 않는다."""
    base = f"{payload['candidateRunId']}.aux-{payload['metric']['name']}"
    path, n = directory / f"{base}.json", 1
    while path.exists():
        n += 1
        path = directory / f"{base}-{n}.json"
    return write_new(path, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


def load(directory: Path) -> list[dict[str, Any]]:
    """run 디렉터리의 보조 지표 파일. 모르는 schema는 읽지 않는다."""
    payloads = []
    for path in sorted(directory.glob("*.aux-*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("schema") != SCHEMA:
            raise ValueError(f"{path.name}: schema {payload.get('schema')!r} is not {SCHEMA}")
        payloads.append(payload)
    return payloads


def summary(payloads: list[dict[str, Any]]) -> pd.DataFrame:
    """파일마다 한 행: 상태 · 이유 · coverage · corpus 값. 측정하지 못한 것도 행으로 남는다."""
    rows = []
    for p in payloads:
        corpus = p["corpus"] or {}
        rows.append({"candidate": p["candidate"], "step": p["step"], "metric": p["metric"]["name"], "state": p["state"], "reason": p["reason"],
                     **{f"coverage_{k}": v for k, v in p["coverage"].items()},
                     "corpus_score": corpus.get("corpusScore", corpus.get("systemScore")), "sentence_mean": corpus.get("sentenceMean"),
                     "signature_or_checkpoint": p["metric"].get("signature") or p["metric"].get("checkpoint")})
    return pd.DataFrame(rows)


def paired(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """같은 지표의 두 후보를 공통으로 채점된 case에서만 짝지어 비교한다. 서로 다른 부분집합 평균으로 순위를 내지 않는다."""
    if a["metric"]["name"] != b["metric"]["name"] or a["metric"].get("signature") != b["metric"].get("signature") or a["metric"].get("checkpoint") != b["metric"].get("checkpoint"):
        raise ValueError("compare only the same metric, signature, and checkpoint")
    key = lambda row: (row["goldCaseId"], row["trial"])
    sa = {key(r): r["score"] for r in a["cases"] if r["score"] is not None}
    sb = {key(r): r["score"] for r in b["cases"] if r["score"] is not None}
    common = sorted(set(sa) & set(sb))
    frame = pd.DataFrame([{"case": k[0], "trial": k[1], a["candidate"]: sa[k], b["candidate"]: sb[k], "diff": sb[k] - sa[k]} for k in common])
    side = lambda p, s: {"candidate": p["candidate"], "records": p["coverage"]["selectedInputs"], "scored": len(s),
                         "failedOrNotRun": p["coverage"]["contractErrors"] + p["coverage"]["callFailed"] + p["coverage"]["notRun"], "onlyHere": len(set(s) - set(common))}
    return {
        "metric": a["metric"]["name"], "common": len(common), "baseline": side(a, sa), "candidate": side(b, sb),
        "meanDiffOnCommon": float(frame["diff"].mean()) if common else None,
        "note": "sentence-level scores on the common scored cases only; corpus chrF of different subsets is not compared",
        "cases": frame,
    }
