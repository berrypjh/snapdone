"""사용자가 가진 이미지 · 원문 · 정답을 로컬 dataset으로 등록한다. 기존 계약(manifest · split JSONL · fixtures)을 그대로 쓰고
검증은 Go `eval validate`가 한다 — 여기서는 sha256 계산 · 사진 복사 · 줄 작성과, 지켜야 할 경계 몇 가지만 확인한다.

- 이름이 `sample-`로 시작하면 거절한다. `sample-*`만 git에 커밋되고 나머지 `tools/evals/datasets/<name>`은 git 제외다
- 이미 있는 dataset 디렉터리를 덮어쓰지 않는다. 임시 디렉터리에 쓰고 Go 검증을 통과한 뒤에만 옮긴다
- 합성(`privacy: synthetic` 또는 `capture:synthetic-render`)을 `golden-benchmark`로 올리지 않는다
- AI가 쓴 정답(`referenceAuthor: "ai"`)은 `annotation.review: draft` · `method: agent-visual`만 허용하고 `reference:ai-draft` 태그를 단다
- 검토 상태 · 방법 · revision · sourceGroupId · split · 태그는 목록에 적힌 그대로 둔다(기본값으로 승격하지 않는다)

실행(저장소 루트): uv --directory tools/evals/lab run python -m snapdone_eval_lab.register <listing.json>
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from .datasets import datasets_dir
from .runner import run_eval

MEDIA_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp"}
SYNTHETIC_CAPTURE = "capture:synthetic-render"
SPLITS = ("dev", "validation", "held-out")
EXPECTED_KEY = {"image-classification": "classification", "text-extraction": "textExtraction", "translation": "translation", "image-typing": "imageTyping"}


def register(listing_path: Path, *, root: Path | None = None) -> Path:
    """목록 파일 하나로 dataset을 만든다. Go 검증을 통과하면 `tools/evals/datasets/<name>` 경로를 돌려준다."""
    listing = json.loads(listing_path.read_text(encoding="utf-8"))
    name, task = listing["name"], listing["task"]
    target = datasets_dir(root) / name
    _check_listing(listing, target)
    staging = Path(tempfile.mkdtemp(prefix=f"snapdone-dataset-{name}-")) / name
    (staging / "fixtures").mkdir(parents=True)
    lines: dict[str, list[str]] = {split: [] for split in SPLITS}
    for row in sorted(listing["cases"], key=lambda r: r["id"]):
        case = _case(row, task, listing, listing_path.parent, staging)
        lines[case["split"]].append(json.dumps(case, ensure_ascii=False))
    for split in SPLITS:
        (staging / f"{split}.jsonl").write_text("".join(line + "\n" for line in lines[split]), encoding="utf-8")
    manifest = {
        "schemaVersion": 1, "name": name, "version": listing.get("version", 1), "task": task, "tier": listing["tier"],
        "license": listing["license"], "guideline": listing["guideline"],
        "splits": {split: {"file": f"{split}.jsonl", "cases": len(lines[split])} for split in SPLITS},
        "targetPerCategory": listing.get("targetPerCategory", {split: 0 for split in SPLITS}),
    }
    (staging / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    run_eval(["validate", "--dataset", str(staging)], (0,))
    shutil.copytree(staging, target)
    return target


def _check_listing(listing: dict[str, Any], target: Path) -> None:
    if listing["name"].startswith("sample-"):
        raise ValueError("sample-* datasets are committed; register real data under another name (it stays out of git)")
    if target.exists():
        raise FileExistsError(f"{target} exists; register under a new name or move the old one aside yourself")
    if listing["task"] not in EXPECTED_KEY:
        raise ValueError(f"task {listing['task']!r} is not one of {sorted(EXPECTED_KEY)}")
    golden = listing["tier"] == "golden-benchmark"
    for row in listing["cases"]:
        synthetic = row["privacy"] == "synthetic" or SYNTHETIC_CAPTURE in row.get("tags", [])
        if golden and synthetic:
            raise ValueError(f"case {row['id']}: synthetic data is not promoted to golden-benchmark")
        if listing["task"] != "translation" and not any(t.startswith("capture:") for t in row.get("tags", [])):
            raise ValueError(f"case {row['id']}: say how the image was made with a capture:<photo|screenshot|scan|synthetic-render> tag")
        annotation = row["annotation"]
        if row.get("referenceAuthor") == "ai" and (annotation["review"] != "draft" or annotation["method"] != "agent-visual"):
            raise ValueError(f"case {row['id']}: an AI-written reference stays draft and agent-visual until a person reviews it")


def _case(row: dict[str, Any], task: str, listing: dict[str, Any], base: Path, staging: Path) -> dict[str, Any]:
    tags = list(row.get("tags", []))
    if row.get("referenceAuthor") == "ai" and "reference:ai-draft" not in tags:
        tags.append("reference:ai-draft")
    case: dict[str, Any] = {
        "schemaVersion": 1, "id": row["id"], "revision": row.get("revision", 1), "task": task, "split": row["split"], "tags": tags,
        "difficulty": row.get("difficulty", "medium"),
        "provenance": {"sourceGroupId": row["sourceGroupId"], "license": row.get("license", listing["license"]), "privacy": row["privacy"],
                       "privacyReview": row["privacyReview"], "generation": row.get("generation", "")},
        "annotation": {**row["annotation"], "guideline": row["annotation"].get("guideline", listing["guideline"])},
        "input": {}, "expected": {EXPECTED_KEY[task]: row["expected"]},
    }
    if row.get("notes"):
        case["notes"] = row["notes"]
    if task == "translation":
        case["input"]["text"] = row["text"]
    else:
        source = (base / row["image"]).resolve()
        suffix = source.suffix.lower()
        if suffix not in MEDIA_TYPES:
            raise ValueError(f"case {row['id']}: {source.name} is not JPEG, PNG, GIF, or WebP")
        data = source.read_bytes()
        (staging / "fixtures" / f"{row['id']}{suffix}").write_bytes(data)
        case["input"]["image"] = {"path": f"fixtures/{row['id']}{suffix}", "mediaType": MEDIA_TYPES[suffix], "sha256": hashlib.sha256(data).hexdigest()}
        if row.get("language"):
            case["input"]["language"] = row["language"]
    return case


def gaps(name: str, *, root: Path | None = None) -> list[str]:
    """dataset이 모델 품질 판단에 쓰이기 전에 채울 빈틈. Go readiness 이유에 lab이 아는 조건(실사진 · 사람 검토 · held-out)을 더한다."""
    directory = datasets_dir(root) / name
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    cases = [json.loads(line) for split in SPLITS for line in (directory / manifest["splits"][split]["file"]).read_text(encoding="utf-8").splitlines() if line.strip()]
    done = run_eval(["validate", "--dataset", str(directory)], (0,))
    notes = [line.strip()[2:] for line in done.stdout.splitlines() if line.strip().startswith("- ")]
    by_split = {split: [c for c in cases if c["split"] == split] for split in SPLITS}
    if not any(SYNTHETIC_CAPTURE not in c["tags"] and c["provenance"]["privacy"] != "synthetic" for c in cases):
        notes.append("no real photo or screenshot: every case is synthetic")
    for split in ("validation", "held-out"):
        human = sum(c["annotation"]["method"] == "human" and c["annotation"]["review"] == "reviewed" for c in by_split[split])
        if human == 0:
            notes.append(f"{split}: no human-reviewed case")
    if not by_split["held-out"]:
        notes.append("held-out is empty: fix it once, before choosing a candidate, and do not look at it while tuning")
    if any("reference:ai-draft" in c["tags"] for c in cases):
        notes.append("AI-written references remain draft until a person reviews them")
    return notes


def main(argv: list[str]) -> int:
    target = register(Path(argv[0]))
    print(f"registered {target}")
    for note in gaps(target.name):
        print(f"- {note}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
