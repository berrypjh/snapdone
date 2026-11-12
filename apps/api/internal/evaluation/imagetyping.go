package evaluation

import (
	"fmt"
	"slices"
)

// v1 — 예측 imageType이 정답 imageType과 같으면 pass. confidence가 없는 계약이라 임계값 · 자동 실행 축이 없음.
var DefaultImageTypingPolicy = ScoringPolicy{Version: "image-typing-exact-v1"}

// 유형 판단 accuracy의 분모 규칙. summary와 문서가 같은 문장을 씀.
const ImageTypingDenominators = "accuracy = correct / selected: failed, timed-out, contract-error, unsupported, not-run, and missing invocations count as wrong; answeredAccuracy = correct / validPredictions; per type, accuracy = correct / support (recall) and precision = correct / predicted as that type"

// case 하나의 유형 판단 판정.
type ImageTypingContribution struct {
	CaseID    string          `json:"caseId"`
	Ran       bool            `json:"ran"`
	Execution ExecutionStatus `json:"execution,omitempty"`
	// 계약 안의 답이 있었는지. 없으면 PredictedType은 __invalid__.
	Predicted     bool   `json:"predicted"`
	GoldType      string `json:"goldType"`
	PredictedType string `json:"predictedType"`
	Correct       bool   `json:"correct"`
	// 실행은 됐지만 답이 계약 밖이라 failed로 기록된 것(error class contract).
	ContractError bool               `json:"contractError"`
	Quality       Quality            `json:"quality"`
	Metrics       map[string]Measure `json:"metrics"`
}

func contributeImageTyping(c Case, obs Observation, ran bool, contract ClassificationContract) ImageTypingContribution {
	k := ImageTypingContribution{CaseID: c.ID, Ran: ran, GoldType: c.Expected.ImageTyping.ImageType, PredictedType: InvalidLabel, Metrics: map[string]Measure{}}
	if ran {
		k.Execution = obs.Status
		k.ContractError = obs.Status == Failed && obs.Failure != nil && obs.Failure.Class == ContractError
	}
	if ran && obs.Status == Completed && obs.ImageTyping != nil && slices.Contains(contract.ImageTypes, obs.ImageTyping.ImageType) {
		k.Predicted, k.PredictedType = true, obs.ImageTyping.ImageType
		k.Correct = k.PredictedType == k.GoldType
	}
	if k.Predicted {
		k.Metrics["image-type-match"] = MeasuredValue(boolToFloat(k.Correct))
		k.Quality = Quality{Outcome: outcome(k.Correct), Checks: []Check{{Name: "image-type", Outcome: outcome(k.Correct)}}}
	} else {
		k.Metrics["image-type-match"] = Missing(Unavailable, "no prediction")
		k.Quality = Quality{Outcome: NotEvaluated, Checks: []Check{}}
	}
	return k
}

// 유형 하나의 집계. Accuracy는 그 유형 정답 case 중 맞힌 몫(recall)이고 실패 · 미실행은 틀린 것으로 셈.
type ImageTypeStats struct {
	Support int `json:"support"`
	Correct int `json:"correct"`
	// 계약 안의 답 중 이 유형으로 답한 수. 맞은 것 포함.
	Predicted int     `json:"predicted"`
	Accuracy  Measure `json:"accuracy"`
	Precision Measure `json:"precision"`
	F1        Measure `json:"f1"`
}

// 한 split · variant · trial의 유형 판단 집계. 분모는 고른 case 전부이고 실행 결과를 숨기지 않음.
// 불변식: Selected = Attempted + Unsupported + NotRun, Attempted = ValidPredictions + ContractErrors + CallFailures.
type ImageTypingSummary struct {
	Policy ScoringPolicy `json:"policy"`
	// production 계약의 유형, 그 순서 그대로. Types · Confusion의 행 순서.
	Labels       []string `json:"labels"`
	Denominators string   `json:"denominators"`
	Selected     int      `json:"selected"`
	// 호출이 끝났거나 실패한 수(completed · failed · timed-out).
	Attempted int `json:"attempted"`
	// adapter가 task를 지원하지 않아 부르지 않음(execution skipped, 실패 kind unsupported-task). 제품 유형 unsupported와 다름.
	Unsupported int `json:"unsupported"`
	// 미실행과 줄이 없는 invocation.
	NotRun   int  `json:"notRun"`
	Complete bool `json:"complete"`
	// 계약 안의 답. 정확도 · precision의 재료.
	ValidPredictions int `json:"validPredictions"`
	// 실행됐지만 답이 계약 밖(error class contract).
	ContractErrors int `json:"contractErrors"`
	// 그 밖의 실패 · timeout.
	CallFailures     int     `json:"callFailures"`
	Correct          int     `json:"correct"`
	Accuracy         Measure `json:"accuracy"`
	AnsweredAccuracy Measure `json:"answeredAccuracy"`
	// support가 있는 유형의 F1 평균. support가 없는 유형은 빼고 MissingLabels에 둠.
	MacroF1       Measure                   `json:"macroF1"`
	MissingLabels []string                  `json:"missingLabels"`
	Types         map[string]ImageTypeStats `json:"types"`
	// 정답 → 답 → 수. 답 열의 __invalid__는 계약 안의 답이 없던 것(실패 · 미실행 · 계약 오류).
	Confusion map[string]map[string]int `json:"confusion"`
	Passed    int                       `json:"passed"`
	PassRate  Measure                   `json:"passRate"`
}

// 고른 case와 관측으로 유형 판단을 집계. 관측이 없는 case는 not-run이고 틀린 것으로 셈.
func EvaluateImageTyping(cases []Case, observations map[string]Observation, contract ClassificationContract, policy ScoringPolicy) (ImageTypingSummary, []ImageTypingContribution) {
	s := ImageTypingSummary{Policy: policy, Labels: slices.Clone(contract.ImageTypes), Denominators: ImageTypingDenominators, Selected: len(cases), Confusion: map[string]map[string]int{}}
	c := newCounts(contract.ImageTypes)
	var contributions []ImageTypingContribution
	for _, kase := range cases {
		obs, ran := observations[kase.ID]
		k := contributeImageTyping(kase, obs, ran, contract)
		contributions = append(contributions, k)
		s.tally(k)
		c.add(k.GoldType, k.PredictedType)
		cell(s.Confusion, k.GoldType, k.PredictedType)
	}
	s.finish(c)
	return s, contributions
}

func (s *ImageTypingSummary) tally(k ImageTypingContribution) {
	switch {
	case !k.Ran || k.Execution == NotRun:
		s.NotRun++
	case k.Execution == Skipped:
		s.Unsupported++
	default:
		s.Attempted++
	}
	switch {
	case k.Predicted:
		s.ValidPredictions++
	case k.ContractError:
		s.ContractErrors++
	case k.Execution == Failed || k.Execution == TimedOut:
		s.CallFailures++
	}
	if k.Correct {
		s.Correct++
		s.Passed++
	}
}

func (s *ImageTypingSummary) finish(c *counts) {
	s.Complete = s.NotRun == 0 && s.Unsupported == 0
	s.Accuracy = rate(s.Correct, s.Selected, "no cases selected")
	s.AnsweredAccuracy = rate(s.Correct, s.ValidPredictions, "no prediction inside the typing contract")
	s.PassRate = rate(s.Passed, s.Selected, "no cases selected")
	var labels map[string]LabelStats
	labels, s.MacroF1, s.MissingLabels = labelStats(c)
	s.Types = map[string]ImageTypeStats{}
	for _, label := range s.Labels {
		l := labels[label]
		s.Types[label] = ImageTypeStats{Support: l.Support, Correct: l.TP, Predicted: l.TP + l.FP, Accuracy: l.Recall, Precision: l.Precision, F1: l.F1}
	}
}

// case result를 evaluator 입력으로 되돌림. 줄이 없는 고른 case는 not-run으로 더해 분모에서 빠지지 않음.
func imageTypingForTrial(meta RunMetadata, results []CaseResult, trial int, contract ClassificationContract) ImageTypingSummary {
	var cases []Case
	observations := map[string]Observation{}
	for _, r := range results {
		if r.Trial != trial {
			continue
		}
		cases = append(cases, Case{ID: r.CaseID, Revision: r.CaseRevision, Task: r.Task, Expected: r.Expected})
		if r.Execution.Status == NotRun {
			continue
		}
		obs := Observation{Task: r.Task, Status: r.Execution.Status}
		if r.Execution.Error != nil {
			obs.Failure = &Failure{Class: r.Execution.Error.Class, Kind: r.Execution.Error.Kind, Message: r.Execution.Error.Message}
		}
		if r.Prediction != nil {
			obs.ImageTyping = r.Prediction.ImageTyping
		}
		observations[r.CaseID] = obs
	}
	slices.SortFunc(cases, func(a, b Case) int { return compareIDs(a.ID, b.ID) })
	summary, _ := EvaluateImageTyping(cases, observations, contract, meta.Policy)
	if missing := len(meta.SelectedCaseIDs) - len(cases); missing > 0 {
		summary.Selected += missing
		summary.NotRun += missing
		summary.Complete = false
		summary.Accuracy = rate(summary.Correct, summary.Selected, "no cases selected")
		summary.PassRate = rate(summary.Passed, summary.Selected, "no cases selected")
	}
	return summary
}

// 두 trial 요약의 품질 축. 유형별 accuracy를 따로 두어 전체 정확도가 경계 유형의 퇴보를 가리지 않게 함.
func imageTypingAxis(b, c ImageTypingSummary) AxisComparison {
	metrics := []MetricDelta{
		delta("accuracy", HigherIsBetter, b.Accuracy, c.Accuracy, true),
		delta("answered-accuracy", HigherIsBetter, b.AnsweredAccuracy, c.AnsweredAccuracy, true),
		delta("macro-f1", HigherIsBetter, b.MacroF1, c.MacroF1, true),
	}
	for _, label := range b.Labels {
		metrics = append(metrics, delta(fmt.Sprintf("type-accuracy:%s", label), HigherIsBetter, b.Types[label].Accuracy, c.Types[label].Accuracy, true))
	}
	return AxisComparison{Axis: "quality", Comparable: slices.Equal(b.Labels, c.Labels), Metrics: metrics}
}

// 유형별 precision · recall · F1 변화. comparison.json의 labels.
func imageTypeDeltas(b, c ImageTypingSummary) []LabelDelta {
	out := []LabelDelta{}
	for _, label := range b.Labels {
		bt, ct := b.Types[label], c.Types[label]
		out = append(out, LabelDelta{
			Label: label, Support: bt.Support,
			Precision: delta("precision", HigherIsBetter, bt.Precision, ct.Precision, true),
			Recall:    delta("recall", HigherIsBetter, bt.Accuracy, ct.Accuracy, true),
			F1:        delta("f1", HigherIsBetter, bt.F1, ct.F1, true),
		})
	}
	return out
}

// 비교 표에 남기는 예측 한 줄 요약.
func describeImageType(r CaseResult) string {
	if r.Prediction == nil || r.Prediction.ImageTyping == nil {
		if r.Execution.Error != nil && r.Execution.Error.Class == ContractError {
			return "contract error (" + string(r.Execution.Status) + ")"
		}
		return "no prediction (" + string(r.Execution.Status) + ")"
	}
	return "imageType " + r.Prediction.ImageTyping.ImageType
}
