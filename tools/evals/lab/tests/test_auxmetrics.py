"""보조 연구 지표 wrapper · 사람 검토 · 번역 계약. 실제 SacreBLEU · COMET 백엔드는 쓰지 않는다(가짜 module로 wrapper만 확인).

여기 통과는 wrapper 동작의 확인이고 실제 chrF · COMET 점수의 검증이 아니다.
"""

import json
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

from snapdone_eval_lab import auxmetrics, reviews, runner, tasks as t
from snapdone_eval_lab.datasets import load_dataset, repository_root
from snapdone_eval_lab.predictions import FIELDS
from snapdone_eval_lab.research import RunPlan, text_hash

ROOT = repository_root()
SMOKE = ROOT / "tools" / "evals" / "lab" / "fixtures" / "smoke"
NOTE = RunPlan(hypothesis="wrapper 확인", changed_variable="없음")


def translation_records(answers: str = "translation-errors.json"):
    tr = load_dataset("sample-translation-boundaries")
    inputs = t.text_inputs(tr, sorted(tr.frame["id"]))
    return tr, t.run_task(t.TRANSLATION, t.fixture_caller(SMOKE / answers), inputs, run_id="cand")


def score(records, cases, config, candidate="cand"):
    return auxmetrics.score_records(records, cases, config, run_id="run", step="translation", candidate=candidate, candidate_run_id=f"run-translation-{candidate}")


@pytest.fixture
def fake_sacrebleu(monkeypatch: pytest.MonkeyPatch):
    """sentence 점수는 hypothesis 길이, corpus 점수는 고정값을 내는 가짜 CHRF. 실제 chrF가 아니다."""
    seen = {}

    class Result:
        def __init__(self, score):
            self.score = score

    class CHRF:
        def sentence_score(self, hypothesis, references):
            seen.setdefault("sentence_refs", []).append(len(references))
            return Result(float(len(hypothesis)))

        def corpus_score(self, hypotheses, references):
            seen["reference_sets"] = references
            return Result(42.0)

        def get_signature(self):
            return "nrefs:var|case:mixed|eff:yes|nc:6|nw:0|space:no|version:fake"

    package, metrics = types.ModuleType("sacrebleu"), types.ModuleType("sacrebleu.metrics")
    metrics.CHRF = CHRF
    package.metrics = metrics
    monkeypatch.setitem(sys.modules, "sacrebleu", package)
    monkeypatch.setitem(sys.modules, "sacrebleu.metrics", metrics)
    monkeypatch.setattr(auxmetrics, "installed", lambda metric: True)
    return seen


def test_states_without_a_backend(monkeypatch: pytest.MonkeyPatch):
    tr, records = translation_records()
    disabled = score(records, tr.cases, auxmetrics.AuxConfig("chrf"))
    assert disabled["state"] == "disabled" and all(row["score"] is None for row in disabled["cases"])
    monkeypatch.setattr(auxmetrics, "installed", lambda metric: False)
    missing = score(records, tr.cases, auxmetrics.AuxConfig("comet", enabled=True))
    assert missing["state"] == "not-installed" and "dependency approval" in missing["reason"] and missing["coverage"]["scored"] == 0
    monkeypatch.setattr(auxmetrics, "installed", lambda metric: True)
    no_checkpoint = score(records, tr.cases, auxmetrics.AuxConfig("comet", enabled=True))
    assert no_checkpoint["state"] == "not-measured" and "download is off" in no_checkpoint["reason"], "no checkpoint is downloaded by default"
    assert no_checkpoint["metric"]["model"] == "Unbabel/wmt22-comet-da" and no_checkpoint["metric"]["allowDownload"] is False


def test_chrf_wrapper_records_provenance_coverage_and_both_aggregates(fake_sacrebleu, tmp_path: Path):
    tr, records = translation_records("translation.json")
    payload = score(records, tr.cases, auxmetrics.AuxConfig("chrf", enabled=True))
    assert payload["state"] == "measured" and payload["schema"] == "snapdone-lab-aux-metrics/v1"
    assert payload["metric"]["signature"].startswith("nrefs:var") and "multi-reference" in payload["referenceRule"]
    coverage = payload["coverage"]
    # 원래 smoke: tr-hours-en은 계약 오류, tr-date-format · tr-mixed-wifi는 기록 없음(not-run).
    assert (coverage["selectedInputs"], coverage["contractErrors"], coverage["notRun"], coverage["scored"]) == (9, 1, 2, 6)
    rows = {row["caseId"]: row for row in payload["cases"]}
    assert rows["tr-hours-en"]["score"] is None and rows["tr-hours-en"]["reason"] == "record is contract-error"
    assert rows["tr-amount"]["outputSha256"] == text_hash("결제할 금액: 12.50달러(세금 포함).") and len(rows["tr-amount"]["referenceSha256"]) == 2
    assert rows["tr-amount"]["inputSha256"] == text_hash("Total due: $12.50 (tax included).")
    assert payload["corpus"]["corpusScore"] == 42.0 and payload["corpus"]["sentenceMean"] != 42.0, "corpus chrF and the sentence mean are different numbers"
    assert len(fake_sacrebleu["reference_sets"]) == 2 and None in fake_sacrebleu["reference_sets"][1], "missing references are padded with None"
    assert "_hypothesis" not in json.dumps(payload)
    first = auxmetrics.write(tmp_path, payload)
    second = auxmetrics.write(tmp_path, payload)
    assert first.name == "run-translation-cand.aux-chrf.json" and second.name == "run-translation-cand.aux-chrf-2.json", "never overwrites"
    assert [p["state"] for p in auxmetrics.load(tmp_path)] == ["measured", "measured"]
    (tmp_path / "x.aux-chrf.json").write_text(json.dumps({"schema": "other"}), encoding="utf-8")
    with pytest.raises(ValueError, match="schema"):
        auxmetrics.load(tmp_path)


def test_default_inputs_are_gold_text_only_and_failures_are_states(fake_sacrebleu, monkeypatch: pytest.MonkeyPatch):
    ocr, tr = load_dataset("sample-ocr-boundaries"), load_dataset("sample-translation-boundaries")
    ocr_records = t.run_task(t.OCR, t.fixture_caller(SMOKE / "ocr.json"), t.image_inputs(ocr, sorted(ocr.frame["id"])), run_id="o")
    chain = t.run_task(t.TRANSLATION, t.copy_source_baseline(), t.chain_inputs(ocr_records, ocr, tr), run_id="c")
    payload = score(chain, tr.cases, auxmetrics.AuxConfig("chrf", enabled=True))
    assert payload["coverage"]["selectedInputs"] == 0 and payload["state"] == "no-cases", "ocr-output is not scored unless asked"
    opted = score(chain, tr.cases, auxmetrics.AuxConfig("chrf", enabled=True, inputs=("ocr-output",)))
    assert opted["state"] == "measured" and {r["goldCaseId"] for r in opted["cases"] if r["score"] is not None} == {"tr-hours-en", "tr-menu-ja"}

    class Broken:
        def sentence_score(self, *_):
            raise RuntimeError("secret detail")

    monkeypatch.setattr(sys.modules["sacrebleu.metrics"], "CHRF", Broken)
    _, records = translation_records()
    broken = score(records, tr.cases, auxmetrics.AuxConfig("chrf", enabled=True))
    assert broken["state"] == "failed" and broken["reason"] == "RuntimeError from the chrf backend" and "secret" not in json.dumps(broken)


def test_comet_wrapper_uses_a_given_checkpoint_and_one_reference(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    calls = {}

    class Output:
        scores, system_score = [0.5] * 9, 0.5

    class Model:
        def predict(self, data, batch_size, gpus):
            calls.update(data=data, batch_size=batch_size, gpus=gpus)
            return Output()

    comet = types.ModuleType("comet")
    comet.download_model = lambda name: (_ for _ in ()).throw(AssertionError("downloads are not allowed by default"))
    comet.load_from_checkpoint = lambda path: calls.setdefault("path", path) and Model()
    monkeypatch.setitem(sys.modules, "comet", comet)
    monkeypatch.setattr(auxmetrics, "installed", lambda metric: True)
    tr, records = translation_records()
    payload = score(records, tr.cases, auxmetrics.AuxConfig("comet", enabled=True, comet_checkpoint=tmp_path / "model.ckpt"))
    assert payload["state"] == "measured" and calls["path"] == str(tmp_path / "model.ckpt")
    assert set(calls["data"][0]) == {"src", "mt", "ref"} and "references[0]" in payload["referenceRule"]
    assert payload["corpus"]["systemScore"] == 0.5 and "not a probability" in payload["metric"]["kind"]


def test_paired_comparison_uses_only_common_scored_cases(fake_sacrebleu):
    tr, errors = translation_records()
    _, smoke = translation_records("translation.json")
    a = score(smoke, tr.cases, auxmetrics.AuxConfig("chrf", enabled=True), "smoke")
    b = score(errors, tr.cases, auxmetrics.AuxConfig("chrf", enabled=True), "errors")
    pair = auxmetrics.paired(a, b)
    assert pair["common"] == 6 and pair["baseline"]["scored"] == 6 and pair["candidate"]["scored"] == 9
    assert pair["candidate"]["onlyHere"] == 3 and pair["baseline"]["failedOrNotRun"] == 3
    assert set(pair["cases"]["case"]) == {r["goldCaseId"] for r in a["cases"] if r["score"] is not None}
    other = dict(b, metric={**b["metric"], "signature": "different"})
    with pytest.raises(ValueError, match="same metric"):
        auxmetrics.paired(a, other)


def test_translation_needed_and_null_contract():
    decode = lambda answer: t.TRANSLATION.decode(answer, t.CaseInput("c", "gold-text", text="원문", source_language="ko", target_language="ko"))
    assert decode({"translationNeeded": False, "translation": None}) == ({"translationNeeded": False, "text": "원문"}, None)
    assert decode({"translationNeeded": False, "translation": ""})[1] == "translation is present although not needed"
    assert decode({"translationNeeded": True, "translation": ""})[1] == "translation is empty"
    assert decode({"translationNeeded": True, "translation": None})[1] == "translation is empty"
    assert decode({"translationNeeded": None, "translation": "x"})[1] == "translationNeeded is outside the task schema"


def test_human_reviews_need_a_named_reviewer(tmp_path: Path):
    with pytest.raises(ValueError, match="reviewer"):
        reviews.add(tmp_path, reviewer=" ", candidate_run_id="r", case_id="c", answer="x", judgement="acceptable")
    with pytest.raises(ValueError, match="judgement"):
        reviews.add(tmp_path, reviewer="Reviewer A", candidate_run_id="r", case_id="c", answer="x", judgement="great")
    assert reviews.load(tmp_path).empty, "no review is not a pass"
    reviews.add(tmp_path, reviewer="Reviewer A", candidate_run_id="r", case_id="tr-negation", answer="7일 이후에는 환불이 가능합니다.", judgement="negation-error")
    loaded = reviews.load(tmp_path)
    assert list(loaded["judgement"]) == ["negation-error"] and loaded.loc[0, "answerSha256"] == text_hash("7일 이후에는 환불이 가능합니다.")


@pytest.mark.skipif(shutil.which("go") is None, reason="go toolchain not installed")
def test_aux_metrics_stay_out_of_replay_and_go_results(fake_sacrebleu, tmp_path: Path):
    """보조 지표 파일이 있어도 replay 기록은 예측만 담고, Go의 chrF · BLEU는 unsupported 그대로다."""
    tr = load_dataset("sample-translation-boundaries")
    step = runner.text_step("translation", t.TRANSLATION, tr, sorted(tr.frame["id"]), [runner.fixture_arm("errors", SMOKE / "translation-errors.json")])
    lab = runner.execute(runner.make_plan("aux", "fixture", [step]), tmp_path / "out", NOTE)
    (run,) = lab.runs
    path = auxmetrics.write(lab.directory, score(run.records, tr.cases, auxmetrics.AuxConfig("chrf", enabled=True), "errors"))
    assert path.parent == lab.directory and path.is_relative_to(tmp_path), "written under the run's own OUT"
    replay = (lab.directory / run.files["replay"]).read_text(encoding="utf-8").splitlines()
    assert all(set(json.loads(line)) <= {name for name, _ in FIELDS} for line in replay)
    lab.replay(tmp_path / "results")
    summary = json.loads((tmp_path / "results" / run.run_id / "summary.json").read_text(encoding="utf-8"))
    quality = summary["variants"][0]["quality"][0]["translation"]
    assert quality["chrf"]["availability"] == "unsupported" and quality["bleu"]["availability"] == "unsupported"
    assert "aux-metrics" not in json.dumps(summary) and "corpusScore" not in json.dumps(summary)
