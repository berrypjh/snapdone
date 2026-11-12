"""사람의 의미 검토 기록(선택). 사람이 notebook에 직접 적은 판정을 연구 run 디렉터리에 덧붙인다. RESEARCH-ONLY.

검토자는 사람 이름(또는 팀 내 식별자)이어야 한다. 모델 · AI 세션이 이 함수를 불러 사람 검토처럼 기록하지 않는다 —
notebook 기본 실행은 아무 검토도 쓰지 않는다. 검토는 Go 채점 · 정답(dataset annotation)을 바꾸지 않는다.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from .research import text_hash

SCHEMA = "snapdone-lab-human-review/v1"
FILE = "human-reviews.jsonl"
JUDGEMENTS = ("acceptable", "acceptable-paraphrase", "meaning-error", "number-error", "date-error", "negation-error", "omission", "other")


def add(directory: Path, *, reviewer: str, candidate_run_id: str, case_id: str, answer: str | None, judgement: str, note: str = "", trial: int = 1) -> Path:
    """검토 한 건을 덧붙인다. 검토한 답의 hash를 남겨, 답이 바뀐 기록에 옛 검토가 붙지 않게 한다."""
    if not reviewer.strip():
        raise ValueError("a human review needs the reviewer's name")
    if judgement not in JUDGEMENTS:
        raise ValueError(f"judgement {judgement!r} is not one of {JUDGEMENTS}")
    entry = {
        "schema": SCHEMA, "reviewerKind": "human", "reviewer": reviewer.strip(), "enteredAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "candidateRunId": candidate_run_id, "caseId": case_id, "trial": trial,
        "answerSha256": text_hash(answer) if answer is not None else None, "judgement": judgement, "note": note,
    }
    path = directory / FILE
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return path


def load(directory: Path) -> pd.DataFrame:
    """run 디렉터리의 사람 검토. 없으면 빈 표다(검토하지 않은 것이지 통과가 아니다)."""
    path = directory / FILE
    columns = ["reviewer", "enteredAt", "candidateRunId", "caseId", "trial", "judgement", "note", "answerSha256"]
    if not path.is_file():
        return pd.DataFrame(columns=columns)
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return pd.DataFrame([r for r in rows if r.get("schema") == SCHEMA and r.get("reviewerKind") == "human"]).reindex(columns=columns)
