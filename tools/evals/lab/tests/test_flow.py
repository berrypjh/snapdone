"""전체 흐름의 경계: 모델 요청에 정답이 새지 않음 · Go compare 종료 코드 · 후보 보고의 출처 · 조건 비교 · 로컬 dataset 등록."""

import copy
import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from snapdone_eval_lab import register, report, runner, tasks as t
from snapdone_eval_lab.datasets import load_dataset, repository_root
from snapdone_eval_lab.providers import RawResponse
from snapdone_eval_lab.research import RunPlan

ROOT = repository_root()
LAB = ROOT / "tools" / "evals" / "lab"
SMOKE = LAB / "fixtures" / "smoke"
NOTE = RunPlan(hypothesis="흐름 확인", changed_variable="없음")
go = pytest.mark.skipif(shutil.which("go") is None, reason="go toolchain not installed")

IMAGE_SPECS = [
    ("sample-image-typing", t.IMAGE_TYPING), ("sample-classification-boundaries", t.IMAGE_CLASSIFICATION), ("sample-ocr-boundaries", t.OCR),
    ("sample-receipt-extraction", t.OCR_FIELDS), ("sample-image-typing", t.RECEIPT_FIELDS), ("sample-ocr-boundaries", t.EXTRACT_AND_TRANSLATE),
]


def _poison(case: dict) -> dict:
    """정답 · annotation · notes를 sentinel로 바꾼 사본. 입력(input)은 그대로 둔다."""
    poisoned = copy.deepcopy(case)
    poisoned["expected"] = json.loads(json.dumps(poisoned["expected"], ensure_ascii=False).replace(': "', ': "SENTINEL-'))
    poisoned["annotation"] = {k: f"SENTINEL-{v}" for k, v in poisoned["annotation"].items()}
    poisoned["notes"] = "SENTINEL-NOTE"
    return poisoned


@pytest.mark.parametrize("name,spec", IMAGE_SPECS, ids=lambda x: getattr(x, "task", x))
def test_image_requests_carry_no_answers(name, spec):
    dataset = load_dataset(name)
    ids = sorted(dataset.frame["id"])
    poisoned = replace(dataset, cases=[_poison(c) for c in dataset.cases])
    assert any("SENTINEL" in json.dumps(c["expected"]) for c in poisoned.cases)
    clean, dirty = t.image_inputs(dataset, ids), t.image_inputs(poisoned, ids)
    for a, b in zip(clean, dirty):
        assert spec.request(a) == spec.request(b) and a == b and "SENTINEL" not in spec.request(b) + repr(b.text)


def test_gold_text_source_is_a_normal_input_and_answers_stay_out():
    tr = load_dataset("sample-translation-boundaries")
    ids = sorted(tr.frame["id"])
    poisoned = replace(tr, cases=[_poison(c) for c in tr.cases])
    for case, clean in zip(t.text_inputs(poisoned, ids), t.text_inputs(tr, ids)):
        request = t.TRANSLATION.request(case)
        assert case == clean and case.text in request and "SENTINEL" not in request + repr(case)


def _fake_provider(id: str):
    candidate = t.Candidate(id, "fixed-prompt-model", "openai", "model-x", "PROMPT")

    def make(spec, budget):
        def fn(case):
            budget.spend()
            return RawResponse("openai", "model-x", "model-x-2026", "stop", '{"imageType": "text"}', 1000, 10, 50, status=200)

        return t.Caller("provider", fn)

    return runner.Arm(candidate, make)


def test_candidate_report_labels_sources_and_never_invents_cost(tmp_path: Path):
    typing = load_dataset("sample-image-typing")
    ids = sorted(typing.frame["id"])
    step = runner.image_step("typing", t.IMAGE_TYPING, typing, ids, [_fake_provider("p"), runner.rule_arm("rule", t.constant_type_baseline("text"))])
    lab = runner.execute(runner.make_plan("rep", "provider", [step], max_calls=4, allow_external=True), tmp_path, NOTE)
    plain = report.candidate_report(lab, tmp_path / "results").set_index("candidate")
    assert plain.loc["p", "cost"] is None and plain.loc["p", "cost_basis"] == "미측정 — 단가 없음", "no price means not measured, not zero"
    assert plain.loc["rule", "cost_basis"] == "미측정 — 단가 없음" and plain.loc["rule", "observed_usage_known"] == 0
    assert plain.loc["p", "observed_input_tokens"] == 4000 and plain.loc["p", "observed_latency_n"] == 4 and plain.loc["p", "go_quality"] == "미채점"
    assert all(c.startswith("미정 — 추가 검증 필요") for c in plain["conclusion"])
    price = {"model-x": {"inputPerMTok": 2.0, "outputPerMTok": 8.0, "currency": "USD", "source": "https://example.com/pricing", "asOf": "2026-11-01"}}
    priced = report.candidate_report(lab, tmp_path / "results", prices=price).set_index("candidate")
    assert priced.loc["p", "cost"] == pytest.approx((4000 * 2.0 + 40 * 8.0) / 1_000_000)
    assert "https://example.com/pricing" in priced.loc["p", "cost_basis"] and "2026-11-01" in priced.loc["p", "cost_basis"]
    with pytest.raises(ValueError, match="source"):
        report.candidate_report(lab, tmp_path / "results", prices={"model-x": {**price["model-x"], "source": "a blog"}})


def test_comparability_names_the_conditions_that_differ(tmp_path: Path):
    typing = load_dataset("sample-image-typing")
    arms = [runner.fixture_arm("smoke", SMOKE / "image-typing.json")]
    a = runner.execute(runner.make_plan("a", "fixture", [runner.image_step("typing", t.IMAGE_TYPING, typing, sorted(typing.frame["id"]), arms)]), tmp_path, NOTE)
    b = runner.execute(runner.make_plan("b", "dry-run", [runner.image_step("typing", t.IMAGE_TYPING, typing, ["receipt-card"], arms)]), tmp_path, NOTE)
    same = runner.comparability(a, "typing", a)
    assert same["same"].all()
    differ = runner.comparability(a, "typing", b).set_index("condition")
    assert not differ.loc["mode", "same"] and not differ.loc["caseIds", "same"] and not differ.loc["labSelectionSha256", "same"]
    assert differ.loc["contract", "same"] and differ.loc["preprocessing", "same"]


@go
def test_go_compare_exit_codes_and_reasons(tmp_path: Path):
    """빌드한 바이너리로 compare: gate 없음 0, gate 실패 4. replay · fixture tier의 officialEligible 사유가 남는다."""
    typing = load_dataset("sample-image-typing")
    step = runner.image_step("typing", t.IMAGE_TYPING, typing, sorted(typing.frame["id"]),
                             [runner.fixture_arm("smoke", SMOKE / "image-typing.json"), runner.rule_arm("rule", t.constant_type_baseline("text"))])
    lab = runner.execute(runner.make_plan("cmp", "fixture", [step]), tmp_path / "out", NOTE)
    replayed = lab.replay(tmp_path / "results")
    assert list(replayed["exit"]) == [0, 0] and list(replayed["partial_cause"]) == ["", ""]
    plain = lab.compare(tmp_path / "results", "typing", "smoke", "rule")
    assert plain["exit"] == 0 and plain["comparable"] is True and plain["gate"] is None
    gated = lab.compare(tmp_path / "results", "typing", "smoke", "rule", comparison_id="cmp-gated", gate=ROOT / "tools/evals/gates/example.json")
    assert gated["exit"] == 4 and gated["gate"]["passed"] is False
    again = lab.compare(tmp_path / "results", "typing", "smoke", "rule")
    assert again["exit"] is None and again["comparable"] is True, "an existing comparison is read, not rerun"
    summary = json.loads((tmp_path / "results" / "cmp-typing-smoke" / "summary.json").read_text(encoding="utf-8"))
    assert summary["officialEligible"] is False and "mode is replay, not a live measurement" in summary["reasons"]
    assert any("software-fixture" in reason for reason in summary["reasons"])
    with pytest.raises(ValueError, match="live runs"):
        runner.run_eval(["run", "--dataset", "x"], (0,))


@go
def test_partial_replay_reports_its_cause(tmp_path: Path):
    tr = load_dataset("sample-translation-boundaries")
    step = runner.text_step("translation", t.TRANSLATION, tr, sorted(tr.frame["id"]), [runner.fixture_arm("smoke", SMOKE / "translation.json")])
    lab = runner.execute(runner.make_plan("partial", "fixture", [step]), tmp_path / "out", NOTE)
    row = lab.replay(tmp_path / "results").iloc[0]
    assert row["exit"] == 3 and row["status"] == "partial" and row["partial_cause"] == "no recorded answer ×2"


# ---- 로컬 dataset 등록 ---------------------------------------------------------------------------------------

def _listing(tmp_path: Path, **overrides) -> Path:
    listing = json.loads((LAB / "templates" / "dataset-listing.example.json").read_text(encoding="utf-8"))
    for case in listing["cases"]:
        case["image"] = str((LAB / "templates" / case["image"]).resolve())
    listing.update(overrides)
    path = tmp_path / "listing.json"
    path.write_text(json.dumps(listing, ensure_ascii=False), encoding="utf-8")
    return path


@go
def test_register_writes_a_validated_local_dataset_and_lists_gaps(tmp_path: Path):
    root = tmp_path / "repo"
    target = register.register(_listing(tmp_path), root=root)
    assert target == root / "tools" / "evals" / "datasets" / "local-receipts-example"
    cases = [json.loads(line) for line in (target / "dev.jsonl").read_text(encoding="utf-8").splitlines()]
    source = LAB.parent / "datasets" / "sample-receipt-extraction" / "fixtures" / "receipt-supply-total.png"
    first = next(c for c in cases if c["id"] == "receipt-a")
    assert (target / first["input"]["image"]["path"]).read_bytes() == source.read_bytes()
    assert first["annotation"]["review"] == "reviewed" and first["annotation"]["method"] == "agent-visual", "review state is kept as written"
    assert next(c for c in cases if c["id"] == "receipt-a-crop")["annotation"]["review"] == "draft"
    gaps = register.gaps("local-receipts-example", root=root)
    assert "no real photo or screenshot: every case is synthetic" in gaps and any(g.startswith("held-out is empty") for g in gaps)
    assert "validation: no human-reviewed case" in gaps and any("tier is synthetic-pilot" in g for g in gaps)
    with pytest.raises(FileExistsError):
        register.register(_listing(tmp_path), root=root)


@go
def test_register_refuses_promotion_leakage_and_committed_names(tmp_path: Path):
    root = tmp_path / "repo"
    with pytest.raises(ValueError, match="committed"):
        register.register(_listing(tmp_path, name="sample-mine"), root=root)
    with pytest.raises(ValueError, match="golden-benchmark"):
        register.register(_listing(tmp_path, tier="golden-benchmark"), root=root)
    listing = json.loads(_listing(tmp_path).read_text(encoding="utf-8"))
    ai = copy.deepcopy(listing)
    ai["cases"][0]["referenceAuthor"] = "ai"
    (tmp_path / "ai.json").write_text(json.dumps(ai, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="AI-written"):
        register.register(tmp_path / "ai.json", root=root)
    untagged = copy.deepcopy(listing)
    untagged["cases"][0]["tags"] = ["language:ko"]
    (tmp_path / "untagged.json").write_text(json.dumps(untagged, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="capture"):
        register.register(tmp_path / "untagged.json", root=root)
    # 같은 원본(sourceGroupId)의 변형이 dev와 validation에 나뉘면 Go 검증이 거절하고 dataset은 생기지 않는다.
    leak = copy.deepcopy(listing)
    leak["cases"][1].update(sourceGroupId="receipt-a", split="validation")
    (tmp_path / "leak.json").write_text(json.dumps(leak, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(RuntimeError, match="source group receipt-a"):
        register.register(tmp_path / "leak.json", root=root)
    assert not (root / "tools" / "evals" / "datasets" / "local-receipts-example").exists()
