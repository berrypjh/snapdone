"""notebook 한 번의 실험: 실행 계획 → 실행 → 저장 → 다시 읽기. 세 notebook(분류 · 추출 · 번역)이 같이 쓴다.

- `Arm` — 후보(`tasks.Candidate`)와 답 얻는 방법. `provider_arm` · `fixture_arm` · `rule_arm`.
- `Step` — 과제 하나를 고른 case에 후보 여러 개로. 연쇄 step은 앞 step의 기록이나 저장된 run의 기록을 입력으로 쓴다.
- `make_plan` — 모드와 실행 조건을 검사하고 호출 계획(step · 후보 · case · trial마다 한 행)을 만든다.
  provider 모드에서 계획 전체의 공급자 호출 수가 `max_calls`를 넘으면 아무것도 부르기 전에 거절한다.
- `execute` — 계획을 실행해 `out/<runId>/`에 쓴다. 그 디렉터리가 이미 있으면 거절한다(덮어쓰지 않음).
- `load` — 저장된 run을 다시 읽는다. 모델을 부르지 않는다.

모드: fixture(기록된 smoke 답 · 규칙 기준선만, 공급자 후보는 거절) · dry-run(계획만, 모든 행 not-run) ·
provider(실제 호출, 외부 전송 승인 · case 전송 태그 · 호출 상한이 모두 필요). fixture · dry-run의 공급자 호출은 0회다.
"""

from __future__ import annotations

import functools
import json
import os
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from .datasets import Dataset, load_dataset, repository_root
from .experiments import load_prompt
from .providers import MAX_RETRIES, CallBudget
from .research import STATES, CaseRecord, RunPlan, case_hash, environment, read_records, records_frame, selection_hash, transfer_blockers, write_new
from .tasks import IDENTIFIER, Caller, CaseInput, Candidate, TaskSpec, chain_inputs, export_run, fixture_caller, function_caller, gold_pairs, image_inputs, provider_caller, run_task, text_inputs

MODES = ("fixture", "dry-run", "provider")
PLAN_FILE = "plan.json"
PLAN_SCHEMA = "snapdone-lab-plan/v1"

# Go replay 과제 → 자리표시 variant의 template(tools/evals/variants).
TEMPLATES = {
    "image-classification": "replay-example.json",
    "image-typing": "image-typing-replay.json",
    "text-extraction": "text-extraction-replay.json",
    "translation": "translation-replay.json",
}

# Go가 아직 채점하지 않는 과제와 그 이유. replay 명령을 만들지 않는다.
UNSUPPORTED = {
    "receipt-fields": "Go에 영수증 필드 과제와 필드 정답 dataset이 아직 없다. 연구 기록만 남긴다",
}
CHAIN_NOTE = "연쇄 진단(OCR 출력 → 번역)은 연구 전용이다. gold 원문 번역 점수와 합치지 않는다"

PLAN_COLUMNS = ["step", "task", "candidate", "kind", "source", "case_id", "trial", "input", "provider_call"]
RECORD_COLUMNS = ["step", "candidate", *CaseRecord.__dataclass_fields__]
STATUS_COLUMNS = ["step", "candidate", "task", "run_id", "go_run_id", "go", "detail"]


# ---- 후보 ------------------------------------------------------------------

@dataclass(frozen=True)
class Arm:
    """후보 하나와 답 얻는 방법. `make(spec, budget)`가 step마다 caller를 만든다."""

    candidate: Candidate
    make: Callable[[TaskSpec, CallBudget], Caller]

    @property
    def calls_provider(self) -> bool:
        return self.candidate.provider is not None

    @property
    def source(self) -> str:
        return "provider" if self.calls_provider else ("fixture-replay" if self.candidate.kind == "smoke-fixture" else self.candidate.kind)


def _ref(path: Path) -> str:
    root = repository_root()
    return str(path.resolve().relative_to(root)) if path.resolve().is_relative_to(root) else str(path)


def provider_arm(id: str, provider: str, model: str, prompt_file: Path, *, base_url: str | None = None, kind: str = "fixed-prompt-model") -> Arm:
    """공급자 모델 후보. 지시문 파일 경로가 지시문 버전이고, sha256은 run 메타데이터가 계산한다."""
    candidate = Candidate(id, kind, provider, model, load_prompt(prompt_file), base_url=base_url, prompt_ref=_ref(prompt_file))
    return Arm(candidate, lambda spec, budget: provider_caller(candidate, spec, budget))


def fixture_arm(id: str, path: Path) -> Arm:
    """기록된 smoke 답을 재생하는 후보. 모델 출력이 아니고 품질 근거가 아니다."""
    return Arm(Candidate(id, "smoke-fixture", prompt_ref=_ref(path)), lambda spec, budget: fixture_caller(path))


def engine_arm(id: str, fn: Callable[[CaseInput], dict[str, Any]], kind: str = "ocr-engine") -> Arm:
    """전용 엔진 후보(OCR 엔진 · 번역 전용 모델). `fn(CaseInput)`이 과제 schema의 dict를 돌려준다 — OCR이면
    `{"readable", "original"}`, OCR_FIELDS면 영수증 필드까지. 해석 · 계약 검사 · 저장은 공급자 후보와 같다.
    엔진 설치 · 가중치는 이 lab이 기본으로 들이지 않는다. 쓰는 사람이 함수로 감싸 넘긴다."""
    return Arm(Candidate(id, kind), lambda spec, budget: function_caller(fn))


def rule_arm(id: str, caller: Caller) -> Arm:
    """규칙 기준선 후보. 모델 성능이 아니라 채점 범위의 바닥이다."""
    return Arm(Candidate(id, "rule-baseline"), lambda spec, budget: caller)


# ---- step ------------------------------------------------------------------

@dataclass(frozen=True)
class Step:
    """과제 하나 · dataset 하나 · 고른 case를 후보마다 돌린다. `inputs`는 앞 step 기록(`step/candidate` → 기록)을 받는다."""

    name: str
    spec: TaskSpec
    dataset: Dataset
    case_ids: tuple[str, ...]
    arms: tuple[Arm, ...]
    inputs: Callable[[dict[str, list[CaseRecord]]], list[CaseInput]]
    # 입력 출처(research.INPUTS): image · gold-text · ocr-output.
    input: str = "image"
    # 연쇄 입력의 출처: {"step", "candidate"}(이 계획 안) 또는 {"runId", "step", "candidate"}(저장된 run, 다시 부르지 않음).
    upstream: dict[str, Any] | None = None


def image_step(name: str, spec: TaskSpec, dataset: Dataset, case_ids: list[str], arms: list[Arm]) -> Step:
    ids = tuple(case_ids)
    return Step(name, spec, dataset, ids, tuple(arms), lambda _: image_inputs(dataset, list(ids)))


def text_step(name: str, spec: TaskSpec, dataset: Dataset, case_ids: list[str], arms: list[Arm]) -> Step:
    """text-only 입력. 모델에는 input.text의 원문 · 출발 · 목표 언어만 간다(정답 · annotation은 가지 않는다)."""
    ids = tuple(case_ids)
    return Step(name, spec, dataset, ids, tuple(arms), lambda _: text_inputs(dataset, list(ids)), "gold-text")


def chain_step(
    name: str, spec: TaskSpec, ocr: Dataset, translation: Dataset, ocr_case_ids: list[str], arms: list[Arm],
    *, upstream: tuple[str, str] | None = None, saved: "SavedOCR | None" = None,
) -> Step:
    """OCR 후보가 실제로 낸 원문을 번역에 넘긴다. 출처는 이 계획의 (step, candidate) 또는 확인을 거친 저장된 OCR run 하나다.

    고른 OCR case는 모두 행으로 남는다. 짝 없음 · 불일치 · 실패는 부르지 않고 이유를 problem에 둔다.
    """
    if (upstream is None) == (saved is None):
        raise ValueError("give exactly one upstream: a step in this plan or a saved run")
    ids = tuple(ocr_case_ids)
    if upstream:
        key, source = f"{upstream[0]}/{upstream[1]}", {"step": upstream[0], "candidate": upstream[1]}
    else:
        key, source = None, saved.provenance()

    def inputs(prior: dict[str, list[CaseRecord]]) -> list[CaseInput]:
        records = prior[key] if key else saved.records
        return chain_inputs(records, ocr, translation, case_ids=list(ids), mismatches=saved.mismatches if saved else None)

    return Step(name, spec, ocr, ids, tuple(arms), inputs, "ocr-output", source)


# ---- 계획 ------------------------------------------------------------------

@dataclass(frozen=True)
class Plan:
    run_id: str
    mode: str
    steps: tuple[Step, ...]
    trials: int
    max_calls: int
    rows: pd.DataFrame

    @property
    def provider_calls(self) -> int:
        """이 계획이 실제로 부를 공급자 호출 수의 상한. dry-run · fixture는 0이다."""
        return int(self.rows["provider_call"].sum()) if self.mode == "provider" else 0

    def summary(self) -> pd.DataFrame:
        """step · 후보마다 행 수와 공급자 호출 여부."""
        if self.rows.empty:
            return pd.DataFrame(columns=["step", "candidate", "source", "rows", "provider_calls"])
        grouped = self.rows.groupby(["step", "candidate", "source"], sort=False)
        return grouped.agg(rows=("case_id", "size"), provider_calls=("provider_call", "sum")).reset_index()


def make_plan(run_id: str, mode: str, steps: list[Step], *, trials: int = 1, max_calls: int = 0, allow_external: bool = False) -> Plan:
    """실행 조건을 검사하고 호출 계획을 만든다. 아무것도 부르지 않는다."""
    if mode not in MODES:
        raise ValueError(f"mode {mode!r} is not one of {MODES}")
    if not IDENTIFIER.match(run_id):
        raise ValueError("run_id must be lowercase letters, digits, and dashes")
    if trials < 1:
        raise ValueError("trials starts at 1")
    seen: set[str] = set()
    for step in steps:
        if mode == "fixture" and any(arm.calls_provider for arm in step.arms):
            raise ValueError(f"fixture mode runs no provider candidate; step {step.name} has one")
        up = step.upstream
        if up and "runId" not in up and f"{up['step']}/{up['candidate']}" not in seen:
            raise ValueError(f"step {step.name} reads {up['step']}/{up['candidate']}, which does not run before it")
        seen.update(f"{step.name}/{arm.candidate.id}" for arm in step.arms)
    rows = pd.DataFrame(
        [
            {"step": s.name, "task": s.spec.task, "candidate": a.candidate.id, "kind": a.candidate.kind, "source": a.source,
             "case_id": c, "trial": t, "input": s.input,
             "provider_call": a.calls_provider}
            for s in steps for a in s.arms for c in s.case_ids for t in range(1, trials + 1)
        ],
        columns=PLAN_COLUMNS,
    )
    plan = Plan(run_id, mode, tuple(steps), trials, max_calls, rows)
    if mode == "provider":
        _check_provider(plan, allow_external)
    return plan


def _check_provider(plan: Plan, allow_external: bool) -> None:
    if not allow_external:
        raise PermissionError("provider mode needs ALLOW_EXTERNAL = True (approval to send cases to the provider)")
    for step in plan.steps:
        if any(arm.calls_provider for arm in step.arms) and (blocked := transfer_blockers(step.dataset, list(step.case_ids))):
            raise PermissionError(f"step {step.name}: cases without transfer:external-ok: {blocked}")
    if plan.provider_calls > plan.max_calls:
        raise ValueError(f"the plan makes {plan.provider_calls} provider calls, over MAX_CALLS={plan.max_calls}; choose fewer cases, candidates, or trials")


# ---- 실행과 읽기 -------------------------------------------------------------

@dataclass(frozen=True)
class CandidateRun:
    step: str
    task: str
    candidate: str
    run_id: str
    records: list[CaseRecord]
    files: dict[str, str | None]


@dataclass(frozen=True)
class LabRun:
    """실행했거나 저장된 run 하나. 이후 notebook 셀은 둘을 구별하지 않는다."""

    directory: Path
    plan: dict[str, Any]
    runs: list[CandidateRun]

    @property
    def run_id(self) -> str:
        return self.plan["runId"]

    def dataset(self, step: str) -> Dataset:
        """step이 쓴 dataset split을 다시 읽는다(정답을 옆에 놓고 보려고). 실행 때 연 split만 연다."""
        info = next(s for s in self.plan["steps"] if s["name"] == step)["dataset"]
        return load_dataset(info["name"], info["split"], allow_held_out=info["split"] == "held-out")

    def records_of(self, step: str, candidate: str) -> list[CaseRecord]:
        return next(r.records for r in self.runs if r.step == step and r.candidate == candidate)

    def states(self) -> pd.DataFrame:
        """step · 후보마다 상태별 case 수. 모든 상태 열이 늘 있다."""
        rows = [{"step": r.step, "candidate": r.candidate, "run_id": r.run_id, **{s: sum(x.state == s for x in r.records) for s in STATES}} for r in self.runs]
        return pd.DataFrame(rows, columns=["step", "candidate", "run_id", *STATES])

    def records(self, step: str | None = None) -> pd.DataFrame:
        """기록을 한 행씩. 기록이 없어도 열은 늘 같다."""
        frames = [records_frame(r.records).assign(step=r.step, candidate=r.candidate) for r in self.runs if r.records and (step is None or r.step == step)]
        if not frames:
            return pd.DataFrame(columns=RECORD_COLUMNS, dtype=object)
        return pd.concat(frames, ignore_index=True).reindex(columns=RECORD_COLUMNS)

    def failures(self) -> pd.DataFrame:
        """답을 쓸 수 없는 행(contract-error · call-failed · not-run)과 이유."""
        frame = self.records()
        return frame.loc[frame["state"] != "answered", ["step", "candidate", "case_id", "trial", "state", "source", "problem"]]

    def go_status(self, results: Path | None = None, policies: dict[str, str] | None = None) -> pd.DataFrame:
        """후보 run마다 Go 채점 상태: scored · not-scored(명령) · unsupported · research-only · no-replay.

        `policies`(Go replay 과제 → policy 버전)를 주면 그 policy로 채점한 Go run(`<runId>-<policy>`)을 본다. 기본 policy는 주지 않는다.
        """
        results = results or repository_root() / "tools" / "evals" / "results"
        steps = {s["name"]: s for s in self.plan["steps"]}
        rows = []
        for r in self.runs:
            policy = _policy(steps[r.step], policies)
            rows.append({"step": r.step, "candidate": r.candidate, "task": r.task, "run_id": r.run_id, "go_run_id": _go_run_id(r.run_id, policy),
                         **_go(r, steps[r.step], self.directory, results, policy)})
        return pd.DataFrame(rows, columns=STATUS_COLUMNS)

    def replay_commands(self, results: Path | None = None, policies: dict[str, str] | None = None) -> list[str]:
        status = self.go_status(results, policies)
        return list(status.loc[status["go"] == "not-scored", "detail"])

    def replay(self, results: Path, policies: dict[str, str] | None = None) -> pd.DataFrame:
        """아직 채점되지 않은 후보 run을 Go CLI(`eval replay`)로 채점한다. 산출물은 Go가 `results`에 쓴다.

        모델을 부르지 않는다(replay). 이미 채점된 run은 다시 하지 않는다. Go가 거절하면 그 오류를 그대로 올린다.
        partial(종료 코드 3)이면 기록이 없어 not-run이 된 case 수와 이유를 함께 낸다.
        """
        steps = {s["name"]: s for s in self.plan["steps"]}
        rows = []
        for run in self.runs:
            policy = _policy(steps[run.step], policies)
            if _go(run, steps[run.step], self.directory, results, policy)["go"] != "not-scored":
                continue
            done = run_eval([*_replay_args(run, steps[run.step], self.directory, policy), "--out", str(results)], REPLAY_OK)
            rows.append({"run_id": _go_run_id(run.run_id, policy), "exit": done.returncode, "status": "partial" if done.returncode == 3 else "completed",
                         "not_run": sum(r.state == "not-run" for r in run.records), "partial_cause": _not_run_cause(run.records)})
        return pd.DataFrame(rows, columns=["run_id", "exit", "status", "not_run", "partial_cause"])

    def compare(self, results: Path, step: str, baseline: str, candidate: str, *, comparison_id: str | None = None, gate: Path | None = None) -> dict[str, Any]:
        """같은 step의 두 후보를 Go `eval compare`로 비교한다. 두 run 모두 Go가 채점했어야 한다.

        Go가 비교 가능성(dataset · selection · split · policy · label 계약 · 채점기)을 판정한다. 종료 코드 0 비교 완료 ·
        3 비교 불가(partial 등) · 4 gate 실패. 결과는 `results/comparisons/<id>/`에 Go가 쓴다.
        """
        ids = {r.candidate: r.run_id for r in self.runs if r.step == step}
        comparison_id = comparison_id or f"{self.run_id}-{step}-{baseline}-vs-{candidate}"
        path = results / "comparisons" / comparison_id / "comparison.json"
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            return {"comparison_id": comparison_id, "exit": None, "comparable": data.get("comparable"), "incomparable": data.get("incomparable"),
                    "gate": data.get("gate"), "path": path, "stderr": "existing comparison read; Go does not overwrite it"}
        args = ["compare", "--out", str(results), "--baseline", f"{ids[baseline]}:{ids[baseline]}", "--candidate", f"{ids[candidate]}:{ids[candidate]}", "--comparison-id", comparison_id]
        if gate:
            args += ["--gate", str(gate)]
        done = run_eval(args, (0, 3, 4))
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        return {"comparison_id": comparison_id, "exit": done.returncode, "comparable": data.get("comparable"), "incomparable": data.get("incomparable"),
                "gate": data.get("gate"), "path": path if path.is_file() else None, "stderr": done.stderr.strip()}


def _not_run_cause(records: list[CaseRecord]) -> str:
    """not-run 기록의 이유별 수. 예: "no recorded answer ×2"."""
    causes: dict[str, int] = {}
    for r in records:
        if r.state == "not-run":
            causes[r.problem or "unknown"] = causes.get(r.problem or "unknown", 0) + 1
    return "; ".join(f"{cause} ×{n}" for cause, n in sorted(causes.items())) or ""


@functools.lru_cache(maxsize=1)
def eval_binary() -> Path:
    """Go eval CLI를 임시 디렉터리에 한 번 빌드한다. `go run`은 종료 코드 3 · 4를 1로 바꾸므로 바이너리를 직접 실행한다."""
    binary = Path(tempfile.mkdtemp(prefix="snapdone-eval-")) / "eval"
    subprocess.run(["go", "build", "-o", str(binary), "./cmd/eval"], cwd=repository_root() / "apps" / "api", env=_go_env(), check=True, capture_output=True)
    return binary


def _go_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY")}


def run_eval(args: list[str], allowed: tuple[int, ...]) -> subprocess.CompletedProcess:
    """빌드한 Go CLI를 저장소 루트 기준으로 실행한다. 모델을 부르는 명령(run · retry)은 여기서 쓰지 않는다."""
    if args[0] in ("run", "retry"):
        raise ValueError("the lab runs replay, compare, and validate only; live runs go through pnpm eval with --allow-api")
    root = repository_root()
    done = subprocess.run([str(eval_binary()), *args, "--root", str(root)], cwd=root / "apps" / "api", env=_go_env(), capture_output=True, text=True)
    if done.returncode not in allowed:
        raise RuntimeError(f"go eval {args[0]} exited {done.returncode}: {done.stderr.strip()}")
    return done


def _policy(step: dict[str, Any], policies: dict[str, str] | None) -> str | None:
    return (policies or {}).get(step["contract"]["replayTask"] or "")


def _go_run_id(run_id: str, policy: str | None) -> str:
    """Go run id. 기본 policy가 아니면 policy를 붙여 같은 기록을 다른 규칙으로 채점한 run과 구분한다."""
    return f"{run_id}-{policy}" if policy else run_id


def _go(run: CandidateRun, step: dict[str, Any], directory: Path, results: Path, policy: str | None = None) -> dict[str, str]:
    if run.task in UNSUPPORTED:
        return {"go": "unsupported", "detail": UNSUPPORTED[run.task]}
    if step.get("upstream"):
        return {"go": "research-only", "detail": CHAIN_NOTE}
    if not run.files.get("replay"):
        return {"go": "no-replay", "detail": "내보낼 replay 기록이 없다(모든 행이 not-run)"}
    summary = results / _go_run_id(run.run_id, policy) / "summary.json"
    if summary.is_file():
        data = json.loads(summary.read_text(encoding="utf-8"))
        return {"go": "scored", "detail": f"{_ref(summary.parent)} · status {data['status']} · officialEligible {data['officialEligible']}"}
    return {"go": "not-scored", "detail": "pnpm eval " + " ".join(_replay_args(run, step, directory, policy))}


def _replay_args(run: CandidateRun, step: dict[str, Any], directory: Path, policy: str | None = None) -> list[str]:
    """Go `eval replay`의 인자. 저장소 루트 기준 상대 경로라 사람이 그대로 실행할 수 있다."""
    dataset = step["dataset"]
    args = ["replay", "--dataset", dataset["name"], "--split", dataset["split"]]
    if step["allowDrafts"]:
        args.append("--allow-drafts")
    if policy:
        args += ["--policy", policy]
    return args + ["--variant", _ref(directory / run.files["variant"]), "--predictions", _ref(directory / run.files["replay"]), "--run-id", _go_run_id(run.run_id, policy)]


# Go replay가 성공으로 끝나는 종료 코드: 0 completed, 3 partial(기록 없는 case가 not-run).
REPLAY_OK = (0, 3)


def execute(plan: Plan, out: Path, note: RunPlan) -> LabRun:
    """계획을 실행하고 `out/<runId>/`에 쓴다. 공급자 호출은 계획 전체가 함께 쓰는 예산 하나로 센다."""
    directory = out / plan.run_id
    directory.mkdir(parents=True, exist_ok=False)
    budget = CallBudget(plan.max_calls if plan.mode == "provider" else 0)
    limits = {"maxCalls": plan.max_calls, "scope": f"plan {plan.run_id}", "sdkRetries": MAX_RETRIES}
    prior: dict[str, list[CaseRecord]] = {}
    runs, steps = [], []
    for step in plan.steps:
        inputs = step.inputs(prior)
        candidates = []
        for arm in step.arms:
            run_id = f"{plan.run_id}-{step.name}-{arm.candidate.id}"
            records = run_task(step.spec, arm.make(step.spec, budget), inputs, run_id=run_id, trials=plan.trials, dry_run=plan.mode == "dry-run")
            prior[f"{step.name}/{arm.candidate.id}"] = records
            template = TEMPLATES.get(step.spec.replay_task or "")
            paths = export_run(
                records, inputs, run_id=run_id, spec=step.spec, candidate=arm.candidate, plan=note, dataset=step.dataset, out=directory, limits=limits,
                settings={"mode": plan.mode, "trials": plan.trials, "step": step.name, "upstream": step.upstream},
                template=repository_root() / "tools" / "evals" / "variants" / template if template else None,
            )
            files = {k: (v.name if v else None) for k, v in paths.items()}
            runs.append(CandidateRun(step.name, step.spec.task, arm.candidate.id, run_id, records, files))
            candidates.append({**arm.candidate.public(), "runId": run_id, "files": files})
        steps.append(_step_json(step, candidates))
    metadata = {
        "schema": PLAN_SCHEMA,
        "runId": plan.run_id,
        "mode": plan.mode,
        "trials": plan.trials,
        "note": asdict(note),
        "limits": {
            **limits,
            "plannedProviderCalls": plan.provider_calls,
            "usedProviderCalls": budget.used,
            "maxHttpRequests": budget.used * (1 + MAX_RETRIES),
            "counts": "logical provider calls across every step and candidate in this plan; retries are 0, so HTTP requests <= calls",
            "cost": "not-measured; the call cap is not a money cap",
        },
        "steps": steps,
        "environment": environment(),
    }
    write_new(directory / PLAN_FILE, json.dumps(metadata, indent=2, ensure_ascii=False) + "\n")
    return LabRun(directory, metadata, runs)


def _step_json(step: Step, candidates: list[dict[str, Any]]) -> dict[str, Any]:
    dataset, ids = step.dataset, sorted(step.case_ids)
    review = dict(zip(dataset.frame["id"], dataset.frame["review"]))
    by_id = {c["id"]: c for c in dataset.cases}
    return {
        "name": step.name,
        "task": step.spec.task,
        "contract": step.spec.contract(),
        "dataset": {"name": dataset.name, "version": dataset.manifest["version"], "tier": dataset.manifest["tier"], "split": dataset.split},
        "caseIds": ids,
        "labSelectionSha256": selection_hash(dataset.name, dataset.manifest["version"], dataset.split, ids),
        # case 내용 hash. 다른 notebook이 이 run을 읽을 때 같은 정답 · 같은 이미지 참조인지 대조한다.
        "caseSha256": {i: case_hash(by_id[i]) for i in ids if i in by_id},
        "allowDrafts": any(review.get(i) != "reviewed" for i in ids),
        "upstream": step.upstream,
        "candidates": candidates,
    }


def load(out: Path, run_id: str) -> LabRun:
    """저장된 run을 읽는다. 모델을 부르지 않고 아무것도 쓰지 않는다."""
    directory = out / run_id
    plan = json.loads((directory / PLAN_FILE).read_text(encoding="utf-8"))
    runs = [
        CandidateRun(step["name"], step["task"], c["id"], c["runId"], read_records(directory / c["files"]["research"]), c["files"])
        for step in plan["steps"] for c in step["candidates"]
    ]
    return LabRun(directory, plan, runs)


def run_or_load(action: str, out: Path, note: RunPlan, *, plan: Plan | None = None, read_run_id: str | None = None) -> LabRun:
    """ACTION에 따라 새로 실행하거나(`run`) 저장된 run을 읽는다(`read`, 모델을 부르지 않음)."""
    if action == "run":
        if plan is None:
            raise ValueError("ACTION = 'run' needs a plan")
        return execute(plan, out, note)
    if action == "read":
        if not read_run_id:
            raise ValueError(f"ACTION = 'read' needs READ_RUN_ID; saved runs in {out}: {saved_runs(out)}")
        return load(out, read_run_id)
    raise ValueError(f"ACTION {action!r} is not 'run' or 'read'")


def contracts(steps: list[Step]) -> pd.DataFrame:
    """step마다 입출력 계약과 Go 채점 지원 여부."""
    rows = []
    for s in steps:
        go = "unsupported" if s.spec.task in UNSUPPORTED else ("research-only" if s.upstream else ("replay" if s.spec.replay_task else "none"))
        rows.append({"step": s.name, "input": s.input, **s.spec.contract(), "go": go})
    return pd.DataFrame(rows)


def candidates(steps: list[Step]) -> pd.DataFrame:
    """step마다 후보 설정. key는 없다. temperature · seed는 보내지 않는다(공급자 기본값, production과 같음)."""
    rows = [{"step": s.name, **{k: v for k, v in a.candidate.public().items() if k != "temperature"}} for s in steps for a in s.arms]
    return pd.DataFrame(rows, columns=["step", "id", "kind", "provider", "requestedModel", "baseUrl", "promptRef"])


@dataclass(frozen=True)
class SavedOCR:
    """다른 notebook(02)이 저장한 OCR 기록과, 참조 dataset과 대조한 결과. 불일치 case는 연쇄에서 부르지 않는다."""

    run_id: str
    step: str
    candidate: str
    dataset: dict[str, Any]
    records: list[CaseRecord]
    # case id → 불일치 이유.
    mismatches: dict[str, str]
    # upstream run을 읽은 OUT. 비용 분석이 그 run의 관측을 따로 읽는다(다시 부르지 않는다).
    out: Path | None = None

    def provenance(self) -> dict[str, Any]:
        return {"runId": self.run_id, "step": self.step, "candidate": self.candidate, "dataset": self.dataset,
                "records": len(self.records), "mismatches": self.mismatches, "out": str(self.out) if self.out else None}


def saved_ocr(out: Path, run_id: str, reference: Dataset, *, step: str = "ocr", candidate: str | None = None) -> SavedOCR:
    """저장된 OCR run을 읽고 참조 dataset(이 kernel에서 연 OCR dataset)과 대조한다. 모델을 부르지 않는다.

    dataset 이름 · version · split, case 내용 hash(정답 · 이미지 참조), 기록의 입력 hash(이미지 byte)가 같아야 한다.
    case id만 같은 다른 사진이나 바뀐 정답은 불일치로 남고, 그 case의 연쇄는 실행하지 않는다.
    """
    lab = load(out, run_id)
    info = next((s for s in lab.plan["steps"] if s["name"] == step), None)
    if info is None:
        raise ValueError(f"run {run_id} has no step {step!r}; steps: {[s['name'] for s in lab.plan['steps']]}")
    names = [c["id"] for c in info["candidates"]]
    candidate = candidate or names[0]
    if candidate not in names:
        raise ValueError(f"step {step} of run {run_id} has no candidate {candidate!r}; candidates: {names}")
    records = lab.records_of(step, candidate)
    ref = {"name": reference.name, "version": reference.manifest["version"], "split": reference.split}
    up = {k: info["dataset"][k] for k in ("name", "version", "split")}
    current = {c["id"]: c for c in reference.cases}
    mismatches: dict[str, str] = {}
    for case_id in info["caseIds"]:
        mismatches[case_id] = _case_mismatch(case_id, up, ref, info.get("caseSha256"), current, records)
    return SavedOCR(run_id, step, candidate, up, records, {k: v for k, v in mismatches.items() if v}, out)


def _case_mismatch(case_id: str, up: dict, ref: dict, hashes: dict | None, current: dict, records: list[CaseRecord]) -> str:
    if up != ref:
        return f"dataset {up['name']}@{up['version']}/{up['split']} is not the reference {ref['name']}@{ref['version']}/{ref['split']}"
    if hashes is None:
        return "upstream run has no case hashes (written before they were recorded); run 02_extraction again"
    if case_id not in current:
        return "case is not in the reference dataset"
    if hashes.get(case_id) != case_hash(current[case_id]):
        return "case content changed since the upstream run (expected text or image reference)"
    image = current[case_id]["input"].get("image", {}).get("sha256")
    seen = {r.input_sha256 for r in records if r.case_id == case_id}
    if seen and seen != {image}:
        return "upstream input image bytes differ from the reference image"
    return ""


CONDITIONS = ("dataset", "split", "caseIds", "labSelectionSha256", "caseSha256", "contract", "input", "modality", "preprocessing", "trials", "mode", "upstream")


def conditions(lab: LabRun, step: str) -> dict[str, Any]:
    """step 하나의 평가 조건: dataset · split · case · selection · case 내용 hash · 계약(schema hash) · 입력 출처 · 전처리 · trial · 모드 · upstream."""
    info = next(s for s in lab.plan["steps"] if s["name"] == step)
    first = next(r for r in lab.runs if r.step == step)
    settings = json.loads((lab.directory / first.files["metadata"]).read_text(encoding="utf-8"))["settings"]
    upstream = info.get("upstream") or {}
    return {
        "dataset": {k: info["dataset"][k] for k in ("name", "version")}, "split": info["dataset"]["split"], "caseIds": info["caseIds"],
        "labSelectionSha256": info["labSelectionSha256"], "caseSha256": info.get("caseSha256"), "contract": info["contract"],
        "input": settings.get("input"), "modality": settings.get("modality"), "preprocessing": settings.get("preprocessing"),
        "trials": lab.plan["trials"], "mode": lab.plan["mode"], "upstream": upstream.get("runId"),
    }


def comparability(a: LabRun, step_a: str, b: LabRun, step_b: str | None = None) -> pd.DataFrame:
    """두 연구 run의 step이 같은 평가 조건인지 조건마다 보인다. 하나라도 다르면 우열을 비교하지 않는다.

    Go `eval compare`는 정본 산출물에서 dataset · selection · policy · label 계약 · 채점기를 다시 판정한다. 이 표는 그 전에
    입력 출처 · 전처리 · trial · 모드 · upstream처럼 연구 기록에만 있는 조건을 본다.
    """
    ca, cb = conditions(a, step_a), conditions(b, step_b or step_a)
    return pd.DataFrame([{"condition": k, "same": ca[k] == cb[k], "a": ca[k], "b": cb[k]} for k in CONDITIONS])


def saved_runs(out: Path) -> list[str]:
    """`out` 아래 plan.json이 있는 run id, 오래된 것부터."""
    return [p.parent.name for p in sorted(out.glob(f"*/{PLAN_FILE}"), key=lambda p: p.stat().st_mtime)]
