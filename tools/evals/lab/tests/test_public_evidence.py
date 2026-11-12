"""공개 자료 근거 카탈로그의 구조. 내용의 사실 여부는 사람이 출처를 다시 열어 확인한다 — 여기서는 모양과 경계만 고정한다."""

import json
import re
from pathlib import Path

CATALOG = Path(__file__).resolve().parents[1] / "catalog" / "public-evidence.json"
KINDS = {"comparison-results", "dataset", "evaluation-tool"}
SOURCE_KEYS = {"id", "title", "url", "kind", "tasks", "languageDirections", "inputType", "evaluationVersion", "checkedOn", "verified", "unverified", "access", "snapdoneLimits"}
CANDIDATE_KEYS = {"publicName", "evidence", "versionMatch", "use", "note"}


def test_catalog_shape_and_boundaries():
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    assert catalog["schema"] == "snapdone-public-evidence/v1" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", catalog["checkedOn"])
    ids = set()
    for source in catalog["sources"]:
        assert set(source) == SOURCE_KEYS, source["id"]
        assert source["kind"] in KINDS and source["url"].startswith("https://") and re.fullmatch(r"\d{4}-\d{2}-\d{2}", source["checkedOn"])
        assert source["snapdoneLimits"], f"{source['id']} states how far it applies to Snapdone"
        ids.add(source["id"])
    for task in ("extraction", "translation"):
        candidates = catalog["candidates"][task]
        assert 2 <= len(candidates) <= 3
        for candidate in candidates:
            assert set(candidate) == CANDIDATE_KEYS
            assert candidate["versionMatch"] in {"unknown", "same-version-confirmed"} and candidate["use"] in {"similar-candidate-basis-only", "same-version-evidence"}
            assert all(e["source"] in ids for e in candidate["evidence"])
            # 공개 점수를 내부 점수 · 순위 축으로 옮기지 않는다: 숫자는 출처 문장 안에만 있다.
            assert not {"score", "rank", "internalScore"} & set(candidate)
            if candidate["versionMatch"] == "unknown":
                assert candidate["use"] == "similar-candidate-basis-only"
