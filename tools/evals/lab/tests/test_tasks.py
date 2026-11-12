"""OCR · 번역 · 제품 유형 판단 실험: 상태 구분 · dry-run 0회 · 연쇄 진단 분리 · 파일 분리 · Go replay. 네트워크를 쓰지 않는다."""

import json
import math
import os
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pandas as pd
import pytest

from snapdone_eval_lab import tasks as t
from snapdone_eval_lab.artifacts import image_typing_quality, load_run, text_quality
from snapdone_eval_lab.datasets import load_dataset, repository_root
from snapdone_eval_lab.predictions import read_jsonl
from snapdone_eval_lab.providers import CallBudget, RawResponse
from snapdone_eval_lab.research import RunPlan, read_records, transfer_blockers, unique_run_id

ROOT = repository_root()
LAB = ROOT / "tools" / "evals" / "lab"
SMOKE = LAB / "fixtures" / "smoke"
PLAN = RunPlan(hypothesis="파이프라인 확인", changed_variable="없음(smoke)")


def ids(dataset):
    return sorted(dataset.frame["id"])


def counting_caller(answer: RawResponse | None):
    calls = []

    def fn(case):
        calls.append(case.case_id)
        return answer

    return t.Caller("provider", fn), calls


def test_dry_run_makes_zero_calls_and_records_not_run():
    ocr = load_dataset("sample-ocr-boundaries")
    caller, calls = counting_caller(RawResponse("openai", "m", None, None, "{}", None, None, 1))
    records = t.run_task(t.OCR, caller, t.image_inputs(ocr, ids(ocr)), run_id="dry", dry_run=True)
    assert calls == [], "dry run never calls"
    assert {r.state for r in records} == {"not-run"} and all(r.elapsed_ms is None and r.source == "dry-run" for r in records)
    assert t.to_replay(records, [], t.OCR, "dry") == [], "not-run is not exported as a failed inference"


def test_call_budget_is_shared_and_leaves_the_rest_not_run():
    """예산은 run이 아니라 계획 전체의 것이다. 다 쓰면 남은 case는 부르지 않고 not-run(실패 아님)이다."""
    ocr = load_dataset("sample-ocr-boundaries")
    budget = CallBudget(3)
    calls = []

    def fn(case):
        budget.spend()
        calls.append(case.case_id)
        return RawResponse("openai", "m", None, None, None, None, None, 5, error="provider returned HTTP 500", status=500)

    caller = t.Caller("provider", fn)
    first = t.run_task(t.OCR, caller, t.image_inputs(ocr, ["en-hours", "no-text"]), run_id="a")
    second = t.run_task(t.OCR, caller, t.image_inputs(ocr, ["ja-menu", "mixed-ko-en"]), run_id="b")
    assert calls == ["en-hours", "no-text", "ja-menu"] and budget.used == 3
    assert [r.state for r in second] == ["call-failed", "not-run"] and second[1].problem == "call budget exhausted"
    assert second[1].http_status is None and second[1].elapsed_ms is None
    failed = first[1]
    assert failed.state == "call-failed" and failed.http_status == 500 and failed.elapsed_source == "local-clock"
    assert failed.usage_source == "not-measured" and failed.input_tokens is None, "missing usage is not zero"
    line = t.to_replay([failed], [], t.OCR, "x")[0]
    assert line.status == "failed" and line.failure == {"class": "provider", "kind": "http-status", "message": "provider returned HTTP 500"}
    assert t.to_replay(second[1:], [], t.OCR, "x") == [], "budget-exhausted rows are not exported as failures"


def test_trials_repeat_each_case():
    ocr = load_dataset("sample-ocr-boundaries")
    records = t.run_task(t.OCR, t.fixture_caller(SMOKE / "ocr.json"), t.image_inputs(ocr, ["en-hours"]), run_id="s", trials=2)
    assert [(r.case_id, r.trial) for r in records] == [("en-hours", 1), ("en-hours", 2)]
    assert [line.trial for line in t.to_replay(records, [], t.OCR, "s")] == [1, 2]


def test_fixture_replay_separates_answers_contract_errors_and_not_run():
    ocr = load_dataset("sample-ocr-boundaries")
    records = {r.case_id: r for r in t.run_task(t.OCR, t.fixture_caller(SMOKE / "ocr.json"), t.image_inputs(ocr, ids(ocr)), run_id="s")}
    assert records["en-hours"].state == "answered" and records["no-text"].output == {"readable": False, "text": ""}
    assert records["mixed-ko-en"].state == "contract-error" and records["mixed-ko-en"].problem == "readable text is empty"
    assert all(r.source == "fixture-replay" and r.elapsed_ms is None for r in records.values()), "smoke answers carry no timing"

    tr = load_dataset("sample-translation-boundaries")
    translated = {r.case_id: r for r in t.run_task(t.TRANSLATION, t.fixture_caller(SMOKE / "translation.json"), t.text_inputs(tr, ids(tr)), run_id="s")}
    assert translated["tr-date-format"].state == "not-run" and translated["tr-hours-en"].state == "contract-error"
    assert translated["tr-korean-source"].output == {"translationNeeded": False, "text": "이 안내문은 이미 한국어로 쓰여 있습니다."}


def test_image_typing_keeps_the_original_answer_and_exports_a_contract_failure():
    typing = load_dataset("sample-image-typing")
    records = {r.case_id: r for r in t.run_task(t.IMAGE_TYPING, t.fixture_caller(SMOKE / "image-typing.json"), t.image_inputs(typing, ids(typing)), run_id="s")}
    assert records["ambiguous-invoice"].state == "contract-error" and records["ambiguous-invoice"].output == {"imageType": "document"}
    assert records["receipt-card"].output == {"imageType": "receipt"}
    validation = load_dataset("sample-image-typing", "validation")
    unanswered = t.run_task(t.IMAGE_TYPING, t.fixture_caller(SMOKE / "image-typing.json"), t.image_inputs(validation, ids(validation)), run_id="s")
    assert [(r.case_id, r.state) for r in unanswered] == [("text-zh", "not-run")]
    lines = {line.case_id: line for line in t.to_replay(list(records.values()) + unanswered, [], t.IMAGE_TYPING, "v")}
    assert lines["receipt-card"].image_type == "receipt" and lines["receipt-card"].prediction is None and lines["receipt-card"].text is None
    # 어휘 밖 답은 정상 unsupported로 바꾸지 않고 계약 실패로 내보낸다. 원래 값은 연구 기록에만 있고 실패 문구는 고정이다.
    assert lines["ambiguous-invoice"].status == "failed" and lines["ambiguous-invoice"].failure == {"class": "contract", "kind": "contract", "message": "imageType is outside the vocabulary"}
    assert "text-zh" not in lines, "not-run is not exported as a failure"
    baseline = t.run_task(t.IMAGE_TYPING, t.constant_type_baseline("text"), t.image_inputs(typing, ["receipt-card"]), run_id="b")
    assert baseline[0].output == {"imageType": "text"} and baseline[0].source == "rule-baseline"


@pytest.mark.skipif(shutil.which("go") is None, reason="go toolchain not installed")
def test_image_typing_round_trips_through_go(tmp_path: Path):
    """smoke 답 · 규칙 기준선 → replay 기록 → Go replay → cases.jsonl · summary.json → 연구용 읽기. 숫자는 Go가 낸다."""
    env = {key: value for key, value in os.environ.items() if key not in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY")}
    binary = tmp_path / "eval"
    subprocess.run(["go", "build", "-o", str(binary), "./cmd/eval"], cwd=ROOT / "apps" / "api", env=env, check=True)
    typing = load_dataset("sample-image-typing")
    inputs = t.image_inputs(typing, ids(typing))
    callers = {"smoke-typing": t.fixture_caller(SMOKE / "image-typing.json"), "rule-always-text": t.constant_type_baseline("text")}
    for run_id, caller in callers.items():
        records = t.run_task(t.IMAGE_TYPING, caller, inputs, run_id=run_id)
        paths = t.export_run(records, inputs, run_id=run_id, spec=t.IMAGE_TYPING, candidate=t.Candidate(run_id, "smoke-fixture"), plan=PLAN, dataset=typing,
                             out=tmp_path / "lab", limits={"maxCalls": 0}, template=ROOT / "tools/evals/variants/image-typing-replay.json")
        done = subprocess.run([str(binary), "replay", "--root", str(ROOT), "--out", str(tmp_path / "results"), "--dataset", "sample-image-typing",
                               "--variant", str(paths["variant"]), "--predictions", str(paths["replay"]), "--run-id", run_id], env=env, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
    smoke = load_run(tmp_path / "results" / "smoke-typing")
    cases = smoke.cases.set_index("case_id")
    assert cases.loc["receipt-card", "predicted_image_type"] == "receipt" and cases.loc["receipt-card", "image_type_check"] == "passed"
    assert cases.loc["ambiguous-invoice", "status"] == "failed" and cases.loc["ambiguous-invoice", "error_class"] == "contract"
    quality = image_typing_quality(smoke.summary)
    counts = quality["counts"].iloc[0]
    assert (counts["selected"], counts["validPredictions"], counts["contractErrors"], counts["correct"]) == (4, 3, 1, 3) and counts["accuracy"] == 0.75
    assert smoke.summary["officialEligible"] is False and "mode is replay, not a live measurement" in smoke.summary["reasons"]
    floor = image_typing_quality(load_run(tmp_path / "results" / "rule-always-text").summary)
    types = floor["types"].set_index("image_type")
    assert floor["counts"].iloc[0]["accuracy"] == 0.25 and types.loc["text", "precision"] == 0.25 and math.isnan(types.loc["receipt", "precision"])
    assert floor["confusion"].loc[("rule-always-text", "receipt"), "text"] == 1
    compared = subprocess.run([str(binary), "compare", "--root", str(ROOT), "--out", str(tmp_path / "results"), "--baseline", "rule-always-text:rule-always-text",
                               "--candidate", "smoke-typing:smoke-typing", "--comparison-id", "typing"], env=env, capture_output=True, text=True)
    assert compared.returncode == 0, compared.stderr
    comparison = json.loads((tmp_path / "results" / "comparisons" / "typing" / "comparison.json").read_text(encoding="utf-8"))
    assert comparison["comparable"] is True and [label["label"] for label in comparison["labels"]] == ["text", "receipt", "unsupported", "ambiguous"]


def test_chain_feeds_real_ocr_output_and_stays_research_only():
    ocr, tr = load_dataset("sample-ocr-boundaries"), load_dataset("sample-translation-boundaries")
    assert t.gold_pairs(ocr, tr) == [("en-hours", "tr-hours-en"), ("ja-menu", "tr-menu-ja")]
    ocr_records = t.run_task(t.OCR, t.fixture_caller(SMOKE / "ocr.json"), t.image_inputs(ocr, ids(ocr)), run_id="ocr-run")
    inputs = {i.case_id: i for i in t.chain_inputs(ocr_records, ocr, tr)}
    menu = inputs["ja-menu"]
    # OCR이 450을 460으로 잘못 읽었다. 연쇄는 그 틀린 원문을 그대로 번역에 넘긴다.
    assert menu.text == "本日のおすすめ\n味噌ラーメン 950円\n餃子 460円", "the chain sees what OCR read, not the gold source"
    assert menu.upstream["runId"] == "ocr-run" and menu.upstream["state"] == "answered" and menu.upstream["text"] == menu.text
    assert menu.upstream["inputSha256"] == next(c for c in ocr.cases if c["id"] == "ja-menu")["input"]["image"]["sha256"]
    assert menu.upstream["textSha256"] == t.text_hash(menu.text) and menu.input_sha256 == t.text_hash(menu.text)
    assert menu.gold == {"dataset": "sample-translation-boundaries", "caseId": "tr-menu-ja"} and menu.skip is None
    # 짝 없음 · OCR 계약 오류 · 읽은 글자 없음은 정답 원문으로 대신하지 않고 이유를 남겨 부르지 않는다.
    assert inputs["en-hours-crop"].skip.startswith("no gold translation case") and inputs["en-hours-crop"].gold is None
    assert inputs["mixed-ko-en"].skip == "no gold translation case pairs this OCR case (sourceGroupId and gold source text)"
    chain = t.run_task(t.TRANSLATION, t.copy_source_baseline(), list(inputs.values()), run_id="chain")
    states = {r.case_id: (r.state, r.problem) for r in chain}
    assert states["ja-menu"][0] == "answered" and states["en-hours-crop"][0] == "not-run" and states["no-text"][0] == "not-run"
    assert {r.input for r in chain} == {"ocr-output"}
    with pytest.raises(ValueError, match="research-only"):
        t.to_replay(chain, list(inputs.values()), t.TRANSLATION, "chain")
    failed = [r for r in ocr_records if r.case_id != "en-hours"] + [replace(next(r for r in ocr_records if r.case_id == "en-hours"), state="contract-error", output=None, problem="readable text is empty")]
    hours = next(i for i in t.chain_inputs(failed, ocr, tr) if i.case_id == "en-hours")
    assert hours.skip == "upstream OCR is contract-error" and hours.text is None

    unread = t.chain_inputs([], ocr, tr)
    skipped = t.run_task(t.TRANSLATION, t.copy_source_baseline(), unread, run_id="chain-empty")
    assert {r.state for r in skipped} == {"not-run"} and skipped[0].upstream["state"] == "not-run"


def test_export_writes_separate_files_and_never_overwrites(tmp_path: Path):
    ocr = load_dataset("sample-ocr-boundaries")
    inputs = t.image_inputs(ocr, ids(ocr))
    candidate = t.Candidate("smoke-ocr", "smoke-fixture")
    records = t.run_task(t.OCR, t.fixture_caller(SMOKE / "ocr.json"), inputs, run_id="smoke-ocr")
    template = ROOT / "tools/evals/variants/text-extraction-replay.json"
    limits = {"maxCalls": 10, "scope": "test"}
    paths = t.export_run(records, inputs, run_id="smoke-ocr", spec=t.OCR, candidate=candidate, plan=PLAN, dataset=ocr, out=tmp_path, limits=limits, template=template)
    assert {p.name for p in tmp_path.iterdir()} == {"smoke-ocr.research.jsonl", "smoke-ocr.run.json", "smoke-ocr.jsonl", "smoke-ocr.json"}
    replay = read_jsonl(paths["replay"])
    assert [r.case_id for r in replay] == ["en-hours", "en-hours-crop", "ja-menu", "mixed-ko-en", "no-text"]
    assert all(r.case_id in {x.case_id for x in records} for r in replay)
    research = read_records(paths["research"])
    assert [r.state for r in research] == [r.state for r in sorted(records, key=lambda r: r.case_id)]
    text = paths["research"].read_text(encoding="utf-8")
    assert "envelope" not in text and "rawText" not in text, "provider originals stay out of shared artifacts"
    meta = json.loads(paths["metadata"].read_text(encoding="utf-8"))
    assert meta["outputs"]["replay"] == "smoke-ocr.jsonl" and meta["states"]["contract-error"] == 1
    assert meta["environment"]["uvLockSha256"] and meta["limits"] == limits
    assert meta["settings"]["contract"]["schemaName"] == "extract_text" and len(meta["settings"]["contract"]["schemaSha256"]) == 64
    assert meta["settings"]["modality"] == ["image"] and meta["settings"]["input"] == ["image"]
    with pytest.raises(FileExistsError):
        t.export_run(records, inputs, run_id="smoke-ocr", spec=t.OCR, candidate=candidate, plan=PLAN, dataset=ocr, out=tmp_path, limits=limits, template=template)
    assert unique_run_id("smoke-ocr", tmp_path) == "smoke-ocr-2"


def test_only_cases_marked_for_external_transfer_may_go_to_a_provider():
    ocr = load_dataset("sample-ocr-boundaries")
    assert transfer_blockers(ocr, ids(ocr)) == []
    legacy = load_dataset("sample-classification")
    assert transfer_blockers(legacy, ids(legacy)) == ["event-01"], "untagged cases are blocked by default"


def test_research_prompt_copies_match_the_product_source():
    """연구용 복사본이 production 지시문과 어긋나면 기준선이 아니다. 줄마다 Go 소스에 있어야 한다."""
    processing = ROOT / "apps" / "api" / "internal" / "processing"
    sources = {
        "product-typing.md": ["typing.go"],
        "product-extract-text.md": ["action.go"],
        "product-extract-and-translate.md": ["action.go"],
        "product-record-expense.md": ["action.go", "receipt.go"],
    }
    for name, files in sources.items():
        go = "\n".join((processing / f).read_text(encoding="utf-8") for f in files)
        for line in (LAB / "prompts" / name).read_text(encoding="utf-8").splitlines():
            assert not line or line in go, f"{name}: {line!r} drifted from {files}"


@pytest.mark.skipif(shutil.which("go") is None, reason="go toolchain not installed")
def test_go_replays_the_text_tasks_without_a_provider(tmp_path: Path):
    """smoke 기록을 Go replay에 넣는다. 공식 결과가 아니고(replay · officialEligible false) 기록 없는 case는 not-run이다."""
    env = {key: value for key, value in os.environ.items() if key not in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY")}
    binary = tmp_path / "eval"
    subprocess.run(["go", "build", "-o", str(binary), "./cmd/eval"], cwd=ROOT / "apps" / "api", env=env, check=True)
    runs = {
        "sample-ocr-boundaries": (t.OCR, "ocr.json", "text-extraction-replay.json", load_dataset("sample-ocr-boundaries"), t.image_inputs),
        "sample-translation-boundaries": (t.TRANSLATION, "translation.json", "translation-replay.json", load_dataset("sample-translation-boundaries"), t.text_inputs),
    }
    for name, (spec, answers, template, dataset, make) in runs.items():
        inputs = make(dataset, ids(dataset))
        run_id = f"smoke-{spec.task}"
        records = t.run_task(spec, t.fixture_caller(SMOKE / answers), inputs, run_id=run_id)
        paths = t.export_run(records, inputs, run_id=run_id, spec=spec, candidate=t.Candidate(run_id, "smoke-fixture"), plan=PLAN, dataset=dataset,
                             out=tmp_path / "lab", limits={"maxCalls": 0}, template=ROOT / "tools/evals/variants" / template)
        args = ["replay", "--root", str(ROOT), "--out", str(tmp_path / "results"), "--dataset", name, "--split", "dev", "--allow-drafts",
                "--variant", str(paths["variant"]), "--predictions", str(paths["replay"]), "--run-id", run_id]
        result = subprocess.run([str(binary), *args], env=env, capture_output=True, text=True)
        summary = json.loads((tmp_path / "results" / run_id / "summary.json").read_text(encoding="utf-8"))
        assert summary["mode"] == "replay" and summary["officialEligible"] is False
        cases = {c["caseId"]: c for c in map(json.loads, (tmp_path / "results" / run_id / "cases.jsonl").read_text(encoding="utf-8").splitlines())}
        not_run = [r.case_id for r in records if r.state == "not-run"]
        assert all(cases[c]["execution"]["status"] == "not-run" for c in not_run)
        assert result.returncode == (3 if not_run else 0), result.stderr


# ---- OCR + 영수증 필드(OCR_FIELDS) ---------------------------------------------------------------------------

def _field(value, resolved=True, candidates=()):
    return {"value": value, "candidates": list(candidates), "resolved": resolved if value is not None else False}


def _ocr_fields(original="가게\n합계 1,000원", **fields):
    answer = {"readable": True, "original": original, "merchant": _field("가게"), "date": _field(None), "total": _field("1000"), "currency": _field("KRW"), "paymentMethod": _field(None)}
    answer.update(fields)
    return answer


def test_ocr_fields_decode_follows_the_product_receipt_contract():
    decode = lambda answer: t.OCR_FIELDS.decode(answer, None)
    output, problem = decode(_ocr_fields())
    assert problem is None and output["text"] == "가게\n합계 1,000원"
    assert output["fields"] == {"merchant": "가게", "total": "1000", "currency": "KRW"}, "null values are omitted, never filled"
    assert decode(_ocr_fields(total=_field("12.50")))[0]["fields"]["total"] == "12.50"
    unresolved, _ = decode(_ocr_fields(total=_field("10000", False, ["10000", "11000"])))
    assert unresolved["fields"]["total"] == "10000" and unresolved["receipt"]["total"]["candidates"] == ["10000", "11000"]
    assert decode(_ocr_fields(total=_field("11,000")))[1] == "total is outside the receipt contract", "separators are outside the product format"
    assert decode(_ocr_fields(date=_field("2026-02-30")))[1] == "date is outside the receipt contract"
    assert decode(_ocr_fields(total=_field("1000", False, ["900"])))[1] == "total is outside the receipt contract", "an unresolved value is one of its candidates"
    assert decode(_ocr_fields(original=""))[1] == "readable text is empty"
    unreadable = {"readable": False, "original": None, **{name: None for name in t.RECEIPT_FIELD_FORMATS}}
    assert decode(unreadable) == ({"readable": False, "text": "", "receipt": {}, "fields": {}}, None)
    assert decode({**unreadable, "total": _field("1000")})[1] == "unreadable answer carries receipt fields"
    assert decode({**_ocr_fields(), "vat": _field("100")})[1] == "model JSON is outside the task schema"


def test_ocr_fields_export_keeps_fields_and_never_turns_failures_into_text():
    receipts = load_dataset("sample-receipt-extraction")
    inputs = t.image_inputs(receipts, ids(receipts))
    records = {r.case_id: r for r in t.run_task(t.OCR_FIELDS, t.fixture_caller(SMOKE / "ocr-fields.json"), inputs, run_id="s")}
    lines = {line.case_id: line for line in t.to_replay(list(records.values()), inputs, t.OCR_FIELDS, "v")}
    assert lines["receipt-usd-decimal"].fields == {"merchant": "CORNER DELI", "date": "2026-03-04", "total": "12.5", "currency": "USD", "payment-method": "VISA"}
    assert lines["receipt-no-currency"].fields == {"merchant": "NIGHT KIOSK", "total": "3.50", "currency": "USD"}
    assert lines["receipt-unreadable"].text == "" and lines["receipt-unreadable"].fields == {}, "a genuine unreadable answer is an empty reading"
    failing = t.Caller("provider", lambda case: RawResponse("openai", "m", None, None, None, None, None, 3, error="provider returned HTTP 503", status=503))
    failed = t.run_task(t.OCR_FIELDS, failing, inputs[:1], run_id="f") + t.run_task(t.OCR_FIELDS, t.fixture_caller(SMOKE / "ocr.json"), inputs[:1], run_id="n")
    assert [r.state for r in failed] == ["call-failed", "not-run"]
    exported = t.to_replay(failed, inputs, t.OCR_FIELDS, "v")
    assert len(exported) == 1 and exported[0].status == "failed" and exported[0].text is None and exported[0].fields is None
    ocr = load_dataset("sample-ocr-boundaries")
    mixed = t.run_task(t.OCR, t.fixture_caller(SMOKE / "ocr.json"), t.image_inputs(ocr, ["mixed-ko-en"]), run_id="c")
    line = t.to_replay(mixed, [], t.OCR, "v")[0]
    assert line.status == "failed" and line.text is None and line.failure["class"] == "contract", "an empty readable answer is a contract error, not an empty text"


def test_ocr_fields_request_and_prompt_carry_no_answers():
    """모델에는 고정 요청 · 이미지 · 지시문만 간다. 정답(acceptedValues · 원문)을 바꿔도 요청은 같다."""
    receipts = load_dataset("sample-receipt-extraction")
    poisoned = [{**c, "expected": {"textExtraction": {**c["expected"]["textExtraction"], "text": "SENTINEL-TEXT",
                 "fields": [{**f, "acceptedValues": ["SENTINEL-VALUE"]} for f in c["expected"]["textExtraction"].get("fields", [])]}}} for c in receipts.cases]
    clean = t.image_inputs(receipts, ids(receipts))
    dirty = t.image_inputs(type(receipts)(receipts.name, receipts.split, receipts.directory, receipts.manifest, poisoned, receipts.frame), ids(receipts))
    assert [t.OCR_FIELDS.request(c) + repr(c) for c in clean] == [t.OCR_FIELDS.request(c) + repr(c) for c in dirty]
    assert all("SENTINEL" not in repr(c) for c in dirty)
    prompt = (LAB / "prompts" / "ocr-receipt-fields-v1.md").read_text(encoding="utf-8")
    product = "\n".join((ROOT / "apps/api/internal/processing" / f).read_text(encoding="utf-8") for f in ("action.go", "receipt.go"))
    new_lines = [line for line in prompt.splitlines() if line and line not in product]
    assert new_lines == ["Then record the expense on this receipt. For each field give only what is printed:"], "only the joining line is new research wording"
    assert "paymentMethod" in prompt and "payment-method" not in prompt, "the model sees product field names; dataset ids stay on the replay side"


@pytest.mark.skipif(shutil.which("go") is None, reason="go toolchain not installed")
def test_ocr_fields_round_trip_through_go(tmp_path: Path):
    """smoke 답 → replay(text + fields) → Go replay → OCR 지표와 field 지표가 따로 나오고 text-pass-v1이 둘 다 본다."""
    env = {key: value for key, value in os.environ.items() if key not in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY")}
    binary = tmp_path / "eval"
    subprocess.run(["go", "build", "-o", str(binary), "./cmd/eval"], cwd=ROOT / "apps" / "api", env=env, check=True)
    receipts = load_dataset("sample-receipt-extraction")
    inputs = t.image_inputs(receipts, ids(receipts))
    records = t.run_task(t.OCR_FIELDS, t.fixture_caller(SMOKE / "ocr-fields.json"), inputs, run_id="fields")
    failing = t.Caller("provider", lambda case: RawResponse("openai", "m", None, None, None, None, None, 3, error="provider returned HTTP 503", status=503))
    records = [r for r in records if r.case_id != "receipt-usd-decimal"] + t.run_task(t.OCR_FIELDS, failing, [i for i in inputs if i.case_id == "receipt-usd-decimal"], run_id="fields")
    paths = t.export_run(records, inputs, run_id="fields", spec=t.OCR_FIELDS, candidate=t.Candidate("fields", "smoke-fixture"), plan=PLAN, dataset=receipts,
                         out=tmp_path / "lab", limits={"maxCalls": 0}, template=ROOT / "tools/evals/variants/text-extraction-replay.json")
    assert '"fields"' in paths["replay"].read_text(encoding="utf-8")
    done = subprocess.run([str(binary), "replay", "--root", str(ROOT), "--out", str(tmp_path / "results"), "--dataset", "sample-receipt-extraction",
                           "--variant", str(paths["variant"]), "--predictions", str(paths["replay"]), "--run-id", "fields"], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    cases = load_run(tmp_path / "results" / "fields").cases.set_index("case_id")
    checks = lambda case: cases.loc[case, "checks"]
    assert checks("receipt-supply-total") == {"text-normalized-exact": "passed", "fields-all-correct": "failed"}, "OCR right, a field wrong"
    assert checks("receipt-paid-printed-date") == {"text-normalized-exact": "failed", "fields-all-correct": "passed"}, "OCR wrong, fields right"
    assert cases.loc["receipt-no-currency", "outcome"] == "passed", "an extra field is outside field accuracy; the notebook shows it as a diagnostic"
    unreadable = cases.loc["receipt-unreadable", "metrics"]
    assert unreadable["cer"]["availability"] == "not-applicable" and unreadable["field-accuracy"]["availability"] == "unsupported"
    failed = cases.loc["receipt-usd-decimal"]
    assert failed["status"] == "failed" and pd.isna(failed["predicted_text"]) and failed["outcome"] == "not-evaluated", "a failure is not an empty reading"
    assert failed["metrics"]["cer"]["availability"] == "unavailable"
    quality = text_quality(load_run(tmp_path / "results" / "fields").summary)
    stats = quality["field_stats"].set_index("field")
    assert (stats.loc["total", "support"], stats.loc["total", "evaluated"], stats.loc["total", "wrong"]) == (4, 3, 1), "the failed case is support but not evaluated"
    assert quality["ocr"].iloc[0]["ocr_and_fields_pass_rate(text-pass-v1)"] == "0.4000"
