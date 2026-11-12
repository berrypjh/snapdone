"""notebook 실행 계획: 모드 · 계획 전체 호출 상한 · 모델 요청에 정답이 없음 · 저장과 다시 읽기 · Go 채점 상태. 네트워크를 쓰지 않는다."""

import copy
import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from snapdone_eval_lab import runner, tasks as t
from snapdone_eval_lab.datasets import load_dataset, repository_root
from snapdone_eval_lab.providers import RawResponse
from snapdone_eval_lab.research import RunPlan

ROOT = repository_root()
LAB = ROOT / "tools" / "evals" / "lab"
SMOKE = LAB / "fixtures" / "smoke"
NOTE = RunPlan(hypothesis="파이프라인 확인", changed_variable="없음(smoke)")


def ids(dataset):
    return sorted(dataset.frame["id"])


def fake_provider_arm(id: str, calls: list, answer: str = '{"readable": false, "original": null}'):
    """provider 후보처럼 예산을 쓰고 부른 횟수를 세는 후보. 네트워크 대신 고정 답을 준다."""
    candidate = t.Candidate(id, "fixed-prompt-model", "openai", "m", "PROMPT")

    def make(spec, budget):
        def fn(case):
            budget.spend()
            calls.append((id, case.case_id))
            return RawResponse("openai", "m", "m-1", "stop", answer, 3, 1, 7, status=200)

        return t.Caller("provider", fn)

    return runner.Arm(candidate, make)


def test_fixture_and_dry_run_never_call_a_provider(tmp_path: Path):
    ocr = load_dataset("sample-ocr-boundaries")
    calls: list = []
    with pytest.raises(ValueError, match="fixture mode"):
        runner.make_plan("x", "fixture", [runner.image_step("ocr", t.OCR, ocr, ids(ocr), [fake_provider_arm("p", calls)])])
    plan = runner.make_plan("dry", "dry-run", [runner.image_step("ocr", t.OCR, ocr, ids(ocr), [fake_provider_arm("p", calls)])])
    assert plan.provider_calls == 0 and plan.rows["provider_call"].all(), "dry-run plans provider rows but calls none"
    lab = runner.execute(plan, tmp_path, NOTE)
    assert calls == [] and set(lab.records()["state"]) == {"not-run"} and set(lab.records()["source"]) == {"dry-run"}
    assert lab.plan["limits"]["usedProviderCalls"] == 0 and lab.go_status(tmp_path / "results")["go"].tolist() == ["no-replay"]


def test_the_call_cap_covers_every_step_candidate_case_and_trial():
    ocr, tr = load_dataset("sample-ocr-boundaries"), load_dataset("sample-translation-boundaries")
    calls: list = []
    steps = [
        runner.image_step("ocr", t.OCR, ocr, ["en-hours", "ja-menu"], [fake_provider_arm("a", calls), fake_provider_arm("b", calls)]),
        runner.chain_step("chain", t.TRANSLATION, ocr, tr, ["en-hours", "ja-menu"], [fake_provider_arm("c", calls)], upstream=("ocr", "a")),
    ]
    # (2 후보 × 2 case + 연쇄 2 case) × 2 trial = 12
    with pytest.raises(ValueError, match="12 provider calls, over MAX_CALLS=11"):
        runner.make_plan("x", "provider", steps, trials=2, max_calls=11, allow_external=True)
    assert calls == []
    assert runner.make_plan("x", "provider", steps, trials=2, max_calls=12, allow_external=True).provider_calls == 12
    with pytest.raises(PermissionError, match="ALLOW_EXTERNAL"):
        runner.make_plan("x", "provider", steps, max_calls=100)
    legacy = load_dataset("sample-classification")
    with pytest.raises(PermissionError, match="transfer:external-ok"):
        runner.make_plan("x", "provider", [runner.image_step("c", t.IMAGE_CLASSIFICATION, legacy, ids(legacy), [fake_provider_arm("p", calls)])], max_calls=9, allow_external=True)
    with pytest.raises(ValueError, match="does not run before"):
        runner.make_plan("x", "dry-run", list(reversed(steps)))


def test_provider_plan_spends_one_budget_and_records_usage(tmp_path: Path):
    ocr = load_dataset("sample-ocr-boundaries")
    calls: list = []
    steps = [runner.image_step("ocr", t.OCR, ocr, ["en-hours", "no-text"], [fake_provider_arm("a", calls), fake_provider_arm("b", calls)])]
    lab = runner.execute(runner.make_plan("prov", "provider", steps, max_calls=4, allow_external=True), tmp_path, NOTE)
    assert len(calls) == 4 and lab.plan["limits"]["usedProviderCalls"] == 4 and lab.plan["limits"]["maxHttpRequests"] == 4
    assert "not a money cap" in lab.plan["limits"]["cost"]
    records = lab.records()
    assert set(records["answered_model"]) == {"m-1"} and set(records["usage_source"]) == {"provider-response"}


def test_model_requests_carry_inputs_only(tmp_path: Path):
    """reference 번역 · 중요 구간 accepted · 정답 · annotation은 모델 요청에 들어가지 않는다. 원문 · 언어는 들어간다."""
    tr = load_dataset("sample-translation-boundaries")
    poisoned = copy.deepcopy(tr.cases)
    for case in poisoned:
        case["expected"]["translation"]["references"] = ["SENTINEL-REFERENCE"]
        for span in case["expected"]["translation"].get("criticalSpans", []):
            span["accepted"] = ["SENTINEL-SPAN"]
        case["annotation"]["guideline"] = "SENTINEL-ANNOTATION"
        case["notes"] = "SENTINEL-NOTE"
    dataset = replace(tr, cases=poisoned)
    seen: list[str] = []
    for case in t.text_inputs(dataset, ids(tr)):
        request = t.TRANSLATION.request(case)
        seen.append(request + repr(case))
        assert case.modality == "text-only" and case.text in request and case.target_language in request
    assert not any("SENTINEL" in text for text in seen)

    ocr = load_dataset("sample-ocr-boundaries")
    for case in t.image_inputs(ocr, ids(ocr)):
        assert case.modality == "image" and t.OCR.request(case) == "Do the task with this image." and case.text is None
    chain = t.chain_inputs(t.run_task(t.OCR, t.fixture_caller(SMOKE / "ocr.json"), t.image_inputs(ocr, ids(ocr)), run_id="o"), ocr, dataset)
    assert all("SENTINEL" not in t.TRANSLATION.request(c) + repr(c) for c in chain), "the chain sends OCR output, not gold"


def test_saved_run_reads_back_without_calling_and_never_overwrites(tmp_path: Path):
    typing = load_dataset("sample-image-typing")
    steps = [runner.image_step("typing", t.IMAGE_TYPING, typing, ids(typing), [runner.fixture_arm("smoke", SMOKE / "image-typing.json"), runner.rule_arm("always-text", t.constant_type_baseline("text"))])]
    plan = runner.make_plan("lab-typing", "fixture", steps)
    lab = runner.execute(plan, tmp_path, NOTE)
    with pytest.raises(FileExistsError):
        runner.execute(plan, tmp_path, NOTE)
    again = runner.load(tmp_path, "lab-typing")
    assert again.states().equals(lab.states()) and again.records().equals(lab.records())
    meta = again.plan["steps"][0]
    assert meta["dataset"]["tier"] == "software-fixture" and meta["caseIds"] == ids(typing) and len(meta["labSelectionSha256"]) == 64
    assert meta["contract"]["replayTask"] == "image-typing" and again.dataset("typing").name == "sample-image-typing"
    status = again.go_status(tmp_path / "results")
    assert set(status["go"]) == {"not-scored"} and all("--dataset sample-image-typing" in c and "--allow-drafts" not in c for c in again.replay_commands(tmp_path / "results"))
    receipts = runner.image_step("receipt", t.RECEIPT_FIELDS, typing, ["receipt-card"], [runner.fixture_arm("smoke-receipt", SMOKE / "receipt-fields.json")])
    fields = runner.execute(runner.make_plan("lab-receipt", "fixture", [receipts]), tmp_path, NOTE)
    assert fields.go_status(tmp_path / "results")["go"].tolist() == ["unsupported"] and fields.replay_commands(tmp_path / "results") == [], "no command for a task Go cannot score"
    assert runner.saved_runs(tmp_path) == ["lab-typing", "lab-receipt"]
    with pytest.raises(ValueError, match="READ_RUN_ID"):
        runner.run_or_load("read", tmp_path, NOTE)


def test_empty_selection_runs_and_keeps_columns(tmp_path: Path):
    empty = load_dataset("sample-classification-boundaries", "validation")
    assert empty.frame.empty and "id" in empty.frame
    lab = runner.execute(runner.make_plan("empty", "fixture", [runner.image_step("c", t.IMAGE_CLASSIFICATION, empty, [], [runner.rule_arm("other", t.constant_category_baseline())])]), tmp_path, NOTE)
    assert lab.records().empty and list(lab.records().columns) == runner.RECORD_COLUMNS
    assert lab.failures().empty and lab.states().loc[0, "not-run"] == 0
    assert lab.go_status(tmp_path / "results")["go"].tolist() == ["no-replay"]


def test_go_status_gives_replay_commands_and_reads_scored_runs(tmp_path: Path):
    ocr, tr, cls = load_dataset("sample-ocr-boundaries"), load_dataset("sample-translation-boundaries"), load_dataset("sample-classification-boundaries")
    steps = [
        runner.image_step("cls", t.IMAGE_CLASSIFICATION, cls, ids(cls), [runner.fixture_arm("smoke", SMOKE / "image-classification.json")]),
        runner.image_step("ocr", t.OCR, ocr, ids(ocr), [runner.fixture_arm("smoke-ocr", SMOKE / "ocr.json")]),
        runner.text_step("tr", t.TRANSLATION, tr, ids(tr), [runner.fixture_arm("smoke-tr", SMOKE / "translation.json")]),
        runner.chain_step("chain", t.TRANSLATION, ocr, tr, ids(ocr), [runner.rule_arm("copy", t.copy_source_baseline())], upstream=("ocr", "smoke-ocr")),
    ]
    lab = runner.execute(runner.make_plan("all", "fixture", steps), tmp_path / "out", NOTE)
    status = lab.go_status(tmp_path / "results").set_index("step")
    assert status.loc["cls", "go"] == "not-scored" and "--dataset sample-classification-boundaries" in status.loc["cls", "detail"]
    assert "--allow-drafts" in status.loc["tr", "detail"] and "--allow-drafts" not in status.loc["cls", "detail"]
    assert status.loc["chain", "go"] == "research-only"
    replay = (lab.directory / "all-cls-smoke.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["prediction"]["category"] for line in replay] == ["foreign_text", "foreign_text", "receipt"]
    scored = tmp_path / "results" / "all-ocr-smoke-ocr"
    scored.mkdir(parents=True)
    (scored / "summary.json").write_text(json.dumps({"status": "completed", "officialEligible": False}), encoding="utf-8")
    assert lab.go_status(tmp_path / "results").set_index("step").loc["ocr", "go"] == "scored"


def test_chain_from_a_saved_run_does_not_call_upstream(tmp_path: Path):
    ocr, tr = load_dataset("sample-ocr-boundaries"), load_dataset("sample-translation-boundaries")
    upstream = runner.execute(runner.make_plan("up", "fixture", [runner.image_step("ocr", t.OCR, ocr, ids(ocr), [runner.fixture_arm("smoke-ocr", SMOKE / "ocr.json")])]), tmp_path, NOTE)
    calls: list = []
    saved = runner.saved_ocr(tmp_path, "up", ocr)
    assert saved.mismatches == {} and saved.candidate == "smoke-ocr" and saved.dataset == {"name": "sample-ocr-boundaries", "version": 1, "split": "dev"}
    step = runner.chain_step("chain", t.TRANSLATION, ocr, tr, ids(ocr), [fake_provider_arm("tr", calls, '{"translationNeeded": true, "translation": "x"}')], saved=saved)
    plan = runner.make_plan("down", "provider", [step], max_calls=5, allow_external=True)
    assert plan.provider_calls == 5, "an upper bound over the selected OCR cases; the saved OCR is read, not called"
    lab = runner.execute(plan, tmp_path, NOTE)
    assert [c[1] for c in calls] == ["en-hours", "ja-menu"] and upstream.run_id == "up", "only paired, answered OCR cases are translated"
    records = {r.case_id: r for r in lab.records_of("chain", "tr")}
    assert {r.upstream["runId"] for r in records.values()} == {"up-ocr-smoke-ocr"}
    assert records["no-text"].state == "not-run" and records["en-hours-crop"].problem.startswith("no gold translation case")
    assert lab.plan["steps"][0]["upstream"]["runId"] == "up" and lab.plan["limits"]["usedProviderCalls"] == 2


def test_saved_ocr_refuses_runs_that_do_not_match_the_reference(tmp_path: Path):
    """case id만 같은 다른 사진 · 바뀐 정답 · 다른 split · hash 없는 옛 run은 연결하지 않고 이유를 남긴다."""
    ocr, tr = load_dataset("sample-ocr-boundaries"), load_dataset("sample-translation-boundaries")
    runner.execute(runner.make_plan("up", "fixture", [runner.image_step("ocr", t.OCR, ocr, ids(ocr), [runner.fixture_arm("smoke-ocr", SMOKE / "ocr.json")])]), tmp_path, NOTE)
    changed = copy.deepcopy(ocr.cases)
    menu = next(c for c in changed if c["id"] == "ja-menu")
    menu["expected"]["textExtraction"]["text"] = "changed"
    photo = next(c for c in changed if c["id"] == "en-hours")
    photo["input"]["image"]["sha256"] = "0" * 64
    reference = replace(ocr, cases=changed)
    saved = runner.saved_ocr(tmp_path, "up", reference)
    assert saved.mismatches["ja-menu"].startswith("case content changed") and saved.mismatches["en-hours"].startswith("case content changed")
    assert "no-text" not in saved.mismatches
    plan_path = tmp_path / "up" / "plan.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    hashes = plan["steps"][0]["caseSha256"]
    plan["steps"][0]["caseSha256"]["en-hours"] = hashes["en-hours"]
    del plan["steps"][0]["caseSha256"]
    old = tmp_path / "old"
    old.mkdir()
    for f in (tmp_path / "up").iterdir():
        (old / f.name).write_bytes(f.read_bytes())
    (old / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    legacy = runner.saved_ocr(tmp_path, "old", ocr)
    assert set(legacy.mismatches) == set(ids(ocr)) and "no case hashes" in legacy.mismatches["en-hours"]
    other_split = runner.saved_ocr(tmp_path, "up", load_dataset("sample-ocr-boundaries", "validation"))
    assert set(other_split.mismatches) == set(ids(ocr)) and "is not the reference" in other_split.mismatches["en-hours"]
    step = runner.chain_step("chain", t.TRANSLATION, ocr, tr, ids(ocr), [runner.rule_arm("copy", t.copy_source_baseline())], saved=saved)
    chained = {r.case_id: r for r in runner.execute(runner.make_plan("down", "fixture", [step]), tmp_path, NOTE).records_of("chain", "copy")}
    assert chained["ja-menu"].state == "not-run" and chained["ja-menu"].problem.startswith("upstream does not match the reference dataset")
    with pytest.raises(ValueError, match="no step"):
        runner.saved_ocr(tmp_path, "up", ocr, step="ocr-fields")


def test_receipt_and_classification_contracts():
    typing = load_dataset("sample-image-typing")
    records = {r.case_id: r for r in t.run_task(t.RECEIPT_FIELDS, t.fixture_caller(SMOKE / "receipt-fields.json"), t.image_inputs(typing, ids(typing)), run_id="r")}
    assert records["receipt-card"].state == "answered" and records["receipt-card"].output["receipt"]["total"]["value"] == "9000" and records["receipt-card"].output["fields"]["total"] == "9000"
    assert records["ambiguous-invoice"].state == "contract-error" and records["ambiguous-invoice"].problem == "total is outside the receipt contract"
    assert records["text-notice"].state == "not-run"
    decode = lambda answer: t.RECEIPT_FIELDS.decode(answer, None)
    field = lambda value, resolved=True, candidates=(): {"value": value, "candidates": list(candidates), "resolved": resolved}
    good = {"readable": True, "merchant": field("가게"), "date": field("2026-02-30"), "total": field("1"), "currency": field(None, False), "paymentMethod": field(None, False)}
    assert decode(good)[1] == "date is outside the receipt contract", "an impossible date is outside the contract like Go time.Parse"
    good["date"] = field("2026-02-28", False, ["2026-02-28", "2026-03-28"])
    assert decode(good)[1] is None
    assert decode({"readable": False, **{k: None for k in t.RECEIPT_FIELD_FORMATS}}) == ({"readable": False, "receipt": {}, "fields": {}}, None)
    assert t.decode_classification({"category": "event", "facts": [], "suggestedAction": "none", "confidence": "low"})[1] is None
    assert t.decode_classification({"category": "meme", "facts": [], "suggestedAction": "none", "confidence": "low"})[1] == "category 'meme' is outside the vocabulary"


@pytest.mark.skipif(shutil.which("go") is None, reason="go toolchain not installed")
def test_lab_run_replays_through_the_go_cli(tmp_path: Path):
    """notebook의 RUN_GO_REPLAY 경로: 채점되지 않은 run만 Go가 채점하고, 다시 부르면 아무것도 하지 않는다."""
    typing = load_dataset("sample-image-typing")
    step = runner.image_step("typing", t.IMAGE_TYPING, typing, ids(typing), [runner.fixture_arm("smoke", SMOKE / "image-typing.json")])
    lab = runner.execute(runner.make_plan("go-typing", "fixture", [step]), tmp_path / "out", NOTE)
    done = lab.replay(tmp_path / "results")
    assert done.to_dict("records") == [{"run_id": "go-typing-typing-smoke", "exit": 0, "status": "completed", "not_run": 0, "partial_cause": ""}]
    assert lab.go_status(tmp_path / "results")["go"].tolist() == ["scored"] and lab.replay(tmp_path / "results").empty
