package evaluation

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"time"
)

// case 하나의 기본 상한. production 처리 상한(processing의 processTimeout)과 같음.
const defaultCaseTimeout = 2 * time.Minute

// run 전체를 멈춘 이유. not-run의 error.message로도 남아 요약이 raw에서 되찾음.
const (
	AbortCancelled = "cancelled"
	AbortBudget    = "budget exhausted"
)

// 무엇을 어떻게 돌릴지. CLI가 채우고 NewPlan이 검증.
type RunRequest struct {
	Dataset  Dataset
	Variants []VariantManifest
	Split    Split
	// 비어 있으면 split 전부. 있으면 그 id만(선택 안의 id여야 함).
	CaseIDs []string
	// 0이면 전부. id 순으로 앞에서 자름.
	Limit  int
	Trials int
	// 채점 자격이 없는 case · held-out 허용. dataset.Select와 같음.
	AllowDrafts  bool
	AllowHeldOut bool
	Mode         Mode
	// live 실행의 명시적 opt-in. 없으면 adapter를 만들지 않음.
	AllowAPI bool
	// 실제 HTTP 왕복(SDK 재시도 포함)의 총 상한. live면 1 이상.
	CallBudget  int
	CaseTimeout time.Duration
	Concurrency int
	Policy      ScoringPolicy
	// production 분류 계약. label hash와 채점의 기준.
	Contract ClassificationContract
	// replay 모드의 기록 출처.
	Replay ReplaySource
	// live 모드에서 이전 run의 끝난 결과. 있으면 그 invocation은 부르지 않고 옮김.
	Carry *Carry
}

// 기록된 관측을 반환. 실측 latency · cost로 저장하지 않음.
type ReplaySource interface {
	Lookup(variantID, caseID string, trial int) (Observation, bool)
}

type PlannedVariant struct {
	Variant
	Supported         bool   `json:"supported"`
	Reason            string `json:"reason,omitempty"`
	Placeholder       bool   `json:"placeholder"`
	MissingCredential bool   `json:"missingCredential"`
}

// 실행 전에 확정한 것. 모델 API를 부르지 않고 생성.
type Plan struct {
	Mode            Mode             `json:"mode"`
	Dataset         DatasetSelection `json:"dataset"`
	SelectedCaseIDs []string         `json:"selectedCaseIds"`
	Variants        []PlannedVariant `json:"variants"`
	Trials          int              `json:"trials"`
	// 지원되는 variant × case × trial.
	Planned       int  `json:"planned"`
	AllowAPI      bool `json:"allowApi"`
	CallBudget    int  `json:"callBudget"`
	CaseTimeoutMs int  `json:"caseTimeoutMs"`
	// 이 상태로는 실행할 수 없는 이유. 비어 있어야 Run이 실행됨.
	Preflight []string `json:"preflight"`

	task         Task
	cases        []LoadedCase
	variants     []VariantManifest
	policy       ScoringPolicy
	contract     ClassificationContract
	timeout      time.Duration
	allowDrafts  bool
	allowHeldOut bool
}

// 요청을 검증하고 case를 선택. 같은 요청은 같은 SelectedCaseIDs와 hash를 냄.
func NewPlan(req RunRequest) (Plan, error) {
	if req.Trials == 0 {
		req.Trials = 1
	}
	if req.Concurrency == 0 {
		req.Concurrency = 1
	}
	if req.CaseTimeout == 0 {
		req.CaseTimeout = defaultCaseTimeout
	}
	if req.Mode == "" {
		req.Mode = Live
	}
	if req.Policy.Version == "" {
		req.Policy = defaultPolicy(req.Dataset.Manifest.Task)
	}
	if !policyFitsTask(req.Policy, req.Dataset.Manifest.Task) {
		return Plan{}, fmt.Errorf("evaluation: policy %s does not apply to %s", req.Policy.Version, req.Dataset.Manifest.Task)
	}
	checks := []error{oneOf("mode", req.Mode, []Mode{Live, Replay}), uniqueVariantIDs(req.Variants)}
	if req.Trials < 1 || req.Limit < 0 {
		checks = append(checks, errors.New("evaluation: trials starts at 1 and limit is not negative"))
	}
	if req.Concurrency != 1 {
		checks = append(checks, errors.New("evaluation: only concurrency 1 is supported"))
	}
	if len(req.Variants) == 0 {
		checks = append(checks, errors.New("evaluation: at least one variant is required"))
	}
	if len(req.Contract.Categories) == 0 || len(req.Contract.Actions) == 0 || len(req.Contract.Confidence) == 0 {
		checks = append(checks, errors.New("evaluation: the classification contract is required"))
	}
	if req.Dataset.Manifest.Task == ImageTyping && (len(req.Contract.ImageTypes) == 0 || req.Contract.TypingHash == "") {
		checks = append(checks, errors.New("evaluation: the typing contract is required for image-typing"))
	}
	for _, v := range req.Variants {
		if v.Task != req.Dataset.Manifest.Task {
			checks = append(checks, fmt.Errorf("evaluation: variant %s is %s but the dataset is %s", v.ID, v.Task, req.Dataset.Manifest.Task))
		}
	}
	if err := errors.Join(checks...); err != nil {
		return Plan{}, err
	}
	selection, err := req.Dataset.Select(req.Split, SelectOptions{AllowDrafts: req.AllowDrafts, AllowHeldOut: req.AllowHeldOut})
	if err != nil {
		return Plan{}, err
	}
	chosen, err := filterCases(selection.Cases, req.CaseIDs, req.Limit)
	if err != nil {
		return Plan{}, err
	}
	plan := Plan{
		Mode: req.Mode, Trials: req.Trials, AllowAPI: req.AllowAPI, CallBudget: req.CallBudget,
		CaseTimeoutMs: int(req.CaseTimeout / time.Millisecond), Preflight: []string{},
		Dataset: DatasetSelection{
			Name: req.Dataset.Manifest.Name, Version: req.Dataset.Manifest.Version, Tier: req.Dataset.Manifest.Tier, Split: req.Split,
			SelectionHash: selectionHash(req.Dataset.Manifest, req.Split, chosen), CaseCount: len(chosen),
		},
		task: req.Dataset.Manifest.Task, cases: chosen, variants: req.Variants, policy: req.Policy, contract: req.Contract, timeout: req.CaseTimeout,
		allowDrafts: req.AllowDrafts, allowHeldOut: req.AllowHeldOut,
	}
	for _, c := range chosen {
		plan.SelectedCaseIDs = append(plan.SelectedCaseIDs, c.ID)
	}
	supported, calling := 0, false
	for _, v := range req.Variants {
		pv := PlannedVariant{Variant: v.Variant(), Supported: v.Supported(), Placeholder: v.Placeholder, MissingCredential: v.MissingCredential()}
		if !pv.Supported {
			pv.Reason = fmt.Sprintf("adapter %s does not support %s (replay only)", v.Adapter, v.Task)
		}
		if pv.Supported || req.Mode == Replay {
			supported++
		}
		if req.Mode == Live && pv.Supported && !req.Carry.covers(v.ID, chosen, req.Trials) {
			calling = calling || v.CallsProvider()
			if pv.Placeholder {
				plan.Preflight = append(plan.Preflight, fmt.Sprintf("variant %s is marked placeholder (model %q); it is not for live runs", v.ID, v.Model))
			}
			if pv.MissingCredential {
				plan.Preflight = append(plan.Preflight, fmt.Sprintf("variant %s: environment variable %s is empty", v.ID, v.APIKeyEnv))
			}
		}
		plan.Variants = append(plan.Variants, pv)
	}
	plan.Planned = supported * len(chosen) * req.Trials
	switch req.Mode {
	case Live:
		if calling && !req.AllowAPI {
			plan.Preflight = append(plan.Preflight, "live run needs the explicit AllowAPI opt-in")
		}
		if calling && req.CallBudget < 1 {
			plan.Preflight = append(plan.Preflight, "live run needs a positive call budget")
		}
	case Replay:
		if req.Replay == nil {
			plan.Preflight = append(plan.Preflight, "replay run needs a replay source")
		}
	}
	return plan, nil
}

// id 필터와 limit. 순서는 Select가 정한 id 순 그대로.
func filterCases(all []LoadedCase, ids []string, limit int) ([]LoadedCase, error) {
	chosen := all
	if len(ids) > 0 {
		known := map[string]LoadedCase{}
		for _, c := range all {
			known[c.ID] = c
		}
		chosen = nil
		for _, id := range slices.Sorted(slices.Values(ids)) {
			c, ok := known[id]
			if !ok {
				return nil, fmt.Errorf("evaluation: case %s is not in the selection", id)
			}
			chosen = append(chosen, c)
		}
	}
	if limit > 0 && limit < len(chosen) {
		chosen = chosen[:limit]
	}
	if len(chosen) == 0 {
		return nil, errors.New("evaluation: no case selected; an empty run is not a benchmark")
	}
	return chosen, nil
}

// variant × case × trial 하나의 결과. Ran이 거짓이면 관측이 없고 Reason이 이유.
type InvocationResult struct {
	VariantID   string       `json:"variantId"`
	CaseID      string       `json:"caseId"`
	Trial       int          `json:"trial"`
	Mode        Mode         `json:"mode"`
	Ran         bool         `json:"ran"`
	Reason      string       `json:"reason,omitempty"`
	Observation *Observation `json:"observation"`
	StartedAt   time.Time    `json:"startedAt"`
	// live면 실측, replay면 not-measured.
	Latency   Measure `json:"latency"`
	WireCalls int     `json:"wireCalls"`
	// 이전 run에서 호출 없이 옮겼다면 그 run id.
	CarriedFrom string `json:"carriedFrom,omitempty"`
}

type RunCounts struct {
	Selected  int `json:"selected"`
	Planned   int `json:"planned"`
	Attempted int `json:"attempted"`
	Completed int `json:"completed"`
	Failed    int `json:"failed"`
	TimedOut  int `json:"timedOut"`
	Skipped   int `json:"skipped"`
	NotRun    int `json:"notRun"`
	WireCalls int `json:"wireCalls"`
	// 이전 run에서 호출 없이 옮긴 결과. Completed에도 들어 있음.
	Carried int `json:"carried"`
}

// 알려진 usage의 합과 그 범위. Unknown이 0이 아니면 합은 전체가 아님.
type UsageCoverage struct {
	InputTokens  Measure `json:"inputTokens"`
	OutputTokens Measure `json:"outputTokens"`
	Known        int     `json:"known"`
	Unknown      int     `json:"unknown"`
}

type RunReport struct {
	Metadata RunMetadata        `json:"metadata"`
	Plan     Plan               `json:"plan"`
	Results  []InvocationResult `json:"results"`
	Counts   RunCounts          `json:"counts"`
	// 중단 이유("cancelled" · "budget exhausted"). 비어 있으면 끝까지 실행됨.
	Abort string        `json:"abort,omitempty"`
	Usage UsageCoverage `json:"usage"`
	Cost  Measure       `json:"cost"`
}

// 실행 시점에 바꿔 끼우는 것. 테스트는 시계 · id · adapter를 가짜로 주입.
type Deps struct {
	Now      func() time.Time
	NewRunID func() string
	// live adapter 생성자. replay만 돌리면 nil이어도 됨.
	NewAdapter AdapterFactory
	Source     Source
}

// 결과를 받는 곳. Begin은 첫 호출 전에, Result는 invocation마다 채점을 마친 CaseResult로 순서대로 호출됨.
// 오류를 반환하면 run이 멈춤.
type Sink interface {
	Begin(meta RunMetadata) error
	Result(result CaseResult) error
}

// 결과만 받는 Sink.
type ResultFunc func(CaseResult)

func (f ResultFunc) Begin(RunMetadata) error { return nil }
func (f ResultFunc) Result(r CaseResult) error {
	f(r)
	return nil
}

// plan을 순서대로 실행. variant → case → trial. 자체 재시도는 없고, 중단되면 남은 것은 not-run.
// sink가 쓰기에 실패하면 그 자리에서 오류로 끝나고 성공으로 보고하지 않음.
func Run(ctx context.Context, req RunRequest, deps Deps, sink Sink) (RunReport, error) {
	plan, err := NewPlan(req)
	if err != nil {
		return RunReport{}, err
	}
	if len(plan.Preflight) > 0 {
		return RunReport{}, errors.New("evaluation: preflight: " + strings.Join(plan.Preflight, "; "))
	}
	if deps.Now == nil {
		deps.Now = time.Now
	}
	if deps.NewRunID == nil {
		deps.NewRunID = func() string { return "run-" + deps.Now().UTC().Format("20060102-150405") }
	}
	if deps.Source.GoVersion == "" {
		deps.Source.GoVersion = runtime.Version()
	}
	report := RunReport{
		Plan: plan, Results: []InvocationResult{}, Cost: Missing(NotMeasured, "no price table"),
		Counts: RunCounts{Selected: len(plan.cases), Planned: plan.Planned},
	}
	report.Metadata = metadata(plan, deps)
	if req.Carry != nil {
		report.Metadata.RetriedFrom = req.Carry.Metadata.RunID
		if err := req.Carry.check(report.Metadata); err != nil {
			return RunReport{}, err
		}
	}
	if sink != nil {
		if err := sink.Begin(report.Metadata); err != nil {
			return report, err
		}
	}
	budget := NewFixedBudget(req.CallBudget)
	r := &runner{ctx: ctx, plan: plan, req: req, deps: deps, budget: budget, report: &report, sink: sink}
	for _, v := range plan.variants {
		if err := r.runVariant(v); err != nil {
			return report, err
		}
	}
	r.finish()
	return report, nil
}

type runner struct {
	ctx     context.Context
	plan    Plan
	req     RunRequest
	deps    Deps
	budget  *FixedBudget
	report  *RunReport
	sink    Sink
	inputs  int
	outputs int
	// 예시를 찾는 곳. retrieval을 쓰는 variant가 처음 돌 때 생성.
	bank *exampleBank
}

func (r *runner) runVariant(v VariantManifest) error {
	// 첫 실제 호출 때 생성. 결과를 전부 옮겨 오는 variant는 만들지 않음.
	var adapter Adapter
	for _, c := range r.plan.cases {
		for trial := 1; trial <= r.plan.Trials; trial++ {
			if carried, ok := r.req.Carry.lookup(v.ID, c.ID, trial); ok {
				carried.StartedAt = r.deps.Now()
				r.report.Counts.Carried++
				if err := r.record(carried, c.Case); err != nil {
					return err
				}
				continue
			}
			result := InvocationResult{VariantID: v.ID, CaseID: c.ID, Trial: trial, Mode: r.plan.Mode, StartedAt: r.deps.Now()}
			switch {
			case r.report.Abort != "":
				result.Reason = r.report.Abort
			case r.ctx.Err() != nil:
				r.report.Abort = AbortCancelled
				result.Reason = r.report.Abort
			case r.plan.Mode == Replay:
				// replay는 기록을 다시 채점할 뿐이라 live adapter가 없는 task도 실행됨.
				obs, found := r.req.Replay.Lookup(v.ID, c.ID, trial)
				if !found {
					result.Reason = "no replay record"
					break
				}
				result.Ran, result.Observation = true, &obs
				result.Latency = Missing(NotMeasured, "replay of a recorded observation")
			case !v.Supported():
				obs := unsupportedObservation(v.Task)
				result.Ran, result.Observation = true, &obs
				result.Latency = Missing(NotApplicable, "not invoked")
			default:
				if adapter == nil {
					var err error
					if adapter, err = r.adapterFor(v); err != nil {
						return err
					}
				}
				r.invoke(adapter, v, c, &result)
			}
			if err := r.record(result, c.Case); err != nil {
				return err
			}
		}
	}
	return nil
}

// baseline은 여기서 만들고, 모델을 부르는 adapter는 주입된 생성자가 생성.
func (r *runner) adapterFor(v VariantManifest) (Adapter, error) {
	if v.Config.Retrieval != nil && r.bank == nil {
		bank, err := newExampleBank(r.req.Dataset.Cases)
		if err != nil {
			return nil, err
		}
		r.bank = bank
	}
	if v.Adapter == AdapterBaseline {
		return newBaselineAdapter(v), nil
	}
	if r.deps.NewAdapter == nil {
		return nil, errors.New("evaluation: a live run needs Deps.NewAdapter")
	}
	return r.deps.NewAdapter(v, r.budget)
}

// live 호출 하나. 예산 거절과 취소는 관측이 아니라 not-run.
func (r *runner) invoke(adapter Adapter, v VariantManifest, c LoadedCase, result *InvocationResult) {
	input, err := AdapterInputOf(c.Case, c.Image)
	if err == nil && v.Config.Retrieval != nil {
		input.Examples, err = r.bank.nearest(c, v.Config.Retrieval.K)
	}
	if err != nil {
		result.Reason = "input rejected: " + err.Error()
		return
	}
	ctx, cancel := context.WithTimeout(r.ctx, r.plan.timeout)
	obs := adapter.Invoke(ctx, input)
	cancel()
	if v.Config.Retrieval != nil {
		obs.Retrieval = traceOf(input.Examples)
	}
	result.WireCalls = obs.Calls
	switch {
	case obs.Failure != nil && obs.Failure.Kind == FailureBudget:
		r.report.Abort = AbortBudget
		result.Reason = r.report.Abort
	case r.ctx.Err() != nil:
		r.report.Abort = AbortCancelled
		result.Reason = r.report.Abort
	default:
		result.Ran, result.Observation = true, &obs
		result.Latency = MeasuredValue(float64(obs.ElapsedMs))
	}
}

// invocation 하나를 세고 report에 더한 뒤, sink가 있으면 채점한 CaseResult를 전달.
func (r *runner) record(result InvocationResult, c Case) error {
	counts := &r.report.Counts
	counts.WireCalls += result.WireCalls
	if !result.Ran {
		counts.NotRun++
	} else {
		obs := result.Observation
		if result.Mode == Live && obs.Status != Skipped {
			counts.Attempted++
		}
		switch obs.Status {
		case Completed:
			counts.Completed++
		case Failed:
			counts.Failed++
		case TimedOut:
			counts.TimedOut++
		case Skipped:
			counts.Skipped++
		}
		in, out := obs.Usage.InputTokens, obs.Usage.OutputTokens
		if in.Availability == Measured && out.Availability == Measured {
			r.report.Usage.Known++
			r.inputs += int(*in.Value)
			r.outputs += int(*out.Value)
		} else if obs.Status != Skipped {
			r.report.Usage.Unknown++
		}
	}
	r.report.Results = append(r.report.Results, result)
	if r.sink != nil {
		return r.sink.Result(NewCaseResult(r.report.Metadata, result, c, r.plan.contract))
	}
	return nil
}

func (r *runner) finish() {
	u := &r.report.Usage
	if u.Known == 0 {
		u.InputTokens = Missing(Unavailable, "no invocation reported usage")
		u.OutputTokens = Missing(Unavailable, "no invocation reported usage")
		return
	}
	u.InputTokens, u.OutputTokens = MeasuredValue(float64(r.inputs)), MeasuredValue(float64(r.outputs))
	if u.Unknown > 0 {
		reason := fmt.Sprintf("sum of %d invocations; %d reported no usage", u.Known, u.Unknown)
		u.InputTokens.Availability, u.InputTokens.Reason = Partial, reason
		u.OutputTokens.Availability, u.OutputTokens.Reason = Partial, reason
	}
}

// adapter를 만들지 않고 낸 미지원 결과. provider 호출은 없음.
func unsupportedObservation(task Task) Observation {
	return Observation{
		Task: task, Status: Skipped, Attempts: []HTTPAttempt{},
		Failure: &Failure{Class: OtherError, Kind: FailureUnsupportedTask, Message: "no adapter supports " + string(task)},
	}
}

func metadata(plan Plan, deps Deps) RunMetadata {
	m := RunMetadata{
		SchemaVersion: RunSchemaVersion, RunID: deps.NewRunID(), StartedAt: deps.Now(), Status: RunRunning, Mode: plan.Mode,
		Source: deps.Source, Dataset: plan.Dataset, SelectedCaseIDs: plan.SelectedCaseIDs,
		Policy: plan.policy, EvaluatorPolicyHash: policyHash(plan.policy), LabelContractHash: labelHash(plan.task, plan.contract),
		Sampling: Sampling{Trials: plan.Trials},
		Controls: Controls{
			TimeoutMs: plan.CaseTimeoutMs, MaxAttempts: 1, Concurrency: 1, AllowAPI: plan.AllowAPI, CallBudget: plan.CallBudget,
			AllowDrafts: plan.allowDrafts, AllowHeldOut: plan.allowHeldOut,
		},
	}
	for _, v := range plan.Variants {
		m.Variants = append(m.Variants, v.Variant)
	}
	return m
}

// production label 목록의 hash. 지시 문구와 무관하게 값만 봄. image-typing은 유형 목록, 나머지 task는 이전과 같은
// category · action · confidence 목록(기존 run의 hash가 바뀌지 않음).
func labelHash(task Task, contract ClassificationContract) string {
	h := sha256.New()
	if task == ImageTyping {
		fmt.Fprintf(h, "imageType:%s\n", strings.Join(contract.ImageTypes, ","))
		return hex.EncodeToString(h.Sum(nil))
	}
	for _, list := range [][]string{contract.Categories, contract.Actions, contract.Confidence} {
		fmt.Fprintf(h, "%s\n", strings.Join(list, ","))
	}
	return hex.EncodeToString(h.Sum(nil))
}

// 채점 규칙의 hash. policy 값이 조금이라도 다르면 달라짐.
func policyHash(policy ScoringPolicy) string {
	encoded, _ := json.Marshal(policy)
	sum := sha256.Sum256(encoded)
	return hex.EncodeToString(sum[:])
}

// 한 variant · trial의 관측을 case id로 모음. 채점(EvaluateClassification)의 입력.
func (r RunReport) Observations(variantID string, trial int) map[string]Observation {
	out := map[string]Observation{}
	for _, result := range r.Results {
		if result.Ran && result.VariantID == variantID && result.Trial == trial {
			out[result.CaseID] = *result.Observation
		}
	}
	return out
}

type GitInfo struct {
	Commit string
	Branch string
	Dirty  bool
}

// 평가에 관여한 소스의 lineage. apiDir 아래 internal/processing · internal/evaluation(과 processingadapter) · internal/evalcli · cmd/eval의 .go 파일과
// go.mod · go.sum만 hash. 다른 파일(설정 · secret)은 읽지 않음.
func CollectSource(apiDir string, git GitInfo) (Source, error) {
	source := Source{Commit: git.Commit, Branch: git.Branch, Dirty: git.Dirty, GoVersion: runtime.Version()}
	var err error
	if source.SourceHash, err = hashFiles(apiDir, []string{"internal/processing", "internal/evaluation", "internal/evaluation/processingadapter", "internal/evalcli", "cmd/eval"}, ".go"); err != nil {
		return Source{}, err
	}
	if source.EvaluatorHash, err = hashFiles(apiDir, []string{"internal/evaluation"}, ".go"); err != nil {
		return Source{}, err
	}
	if source.ModuleHash, err = hashFiles(apiDir, []string{"."}, ".mod", ".sum"); err != nil {
		return Source{}, err
	}
	return source, nil
}

// 디렉터리들(재귀 없음)의 주어진 확장자 파일을 상대 경로순으로 hash. 없는 디렉터리는 건너뜀.
func hashFiles(root string, dirs []string, extensions ...string) (string, error) {
	var paths []string
	for _, dir := range dirs {
		entries, err := os.ReadDir(filepath.Join(root, dir))
		if errors.Is(err, os.ErrNotExist) {
			continue
		}
		if err != nil {
			return "", err
		}
		for _, entry := range entries {
			if !entry.IsDir() && slices.Contains(extensions, filepath.Ext(entry.Name())) {
				paths = append(paths, filepath.ToSlash(filepath.Join(dir, entry.Name())))
			}
		}
	}
	slices.Sort(paths)
	h := sha256.New()
	for _, rel := range paths {
		data, err := os.ReadFile(filepath.Join(root, filepath.FromSlash(rel)))
		if err != nil {
			return "", err
		}
		fmt.Fprintf(h, "%s\n%d\n", rel, len(data))
		h.Write(data)
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}
