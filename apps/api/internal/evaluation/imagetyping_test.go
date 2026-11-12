package evaluation

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const typingDataset = "testdata/datasets/typing-fixture"

func typed(imageType string) Observation {
	return Observation{Task: ImageTyping, Status: Completed, ImageTyping: &ImageTypingPrediction{ImageType: imageType}}
}

func typingFailure(status ExecutionStatus, class ErrorClass, kind FailureKind) Observation {
	return Observation{Task: ImageTyping, Status: status, Failure: &Failure{Class: class, Kind: kind, Message: "fixed phrase"}}
}

func typingVariant(id string) VariantManifest {
	v := variant(id, "openai")
	v.Task, v.ExpectedContractHash = ImageTyping, contract.TypingHash
	return v
}

func replayTyping(t *testing.T, root, runID string, records replayMap) *RunWriter {
	t.Helper()
	ds, err := LoadDataset(typingDataset, contract)
	if err != nil {
		t.Fatal(err)
	}
	w, err := NewRunWriter(root, contract, fixedClock)
	if err != nil {
		t.Fatal(err)
	}
	d := deps(nil)
	d.NewRunID = func() string { return runID }
	req := RunRequest{Dataset: ds, Variants: []VariantManifest{typingVariant("tv")}, Split: Dev, Mode: Replay, Replay: records, Contract: contract}
	report, err := Run(context.Background(), req, d, w)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := w.Finish(report); err != nil {
		t.Fatal(err)
	}
	return w
}

// golden과 같은 기록: 네 유형의 정답 · receipt ↔ ambiguous 양방향 경계 오답 · 호출 실패 · 계약 오류 · 기록 없음(not-run).
func typingGoldenRecords() replayMap {
	return replayMap{
		"tv/text-1":        typed("text"),
		"tv/text-2":        typingFailure(Failed, ProviderError, FailureHTTPStatus),
		"tv/receipt-1":     typed("receipt"),
		"tv/receipt-2":     typed("ambiguous"),
		"tv/unsupported-1": typed("unsupported"),
		"tv/unsupported-2": typingFailure(Failed, ContractError, FailureContract),
		"tv/ambiguous-1":   typed("receipt"),
	}
}

func loadTypingCases(t *testing.T) []Case {
	t.Helper()
	ds, err := LoadDataset(typingDataset, contract)
	if err != nil {
		t.Fatal(err)
	}
	var cases []Case
	for _, c := range ds.Cases {
		cases = append(cases, c.Case)
	}
	return cases
}

func observationsByCase(records replayMap) map[string]Observation {
	out := map[string]Observation{}
	for key, obs := range records {
		out[strings.Split(key, "/")[1]] = obs
	}
	return out
}

func TestImageTypingSummaryCountsEveryOutcomeAndBoundary(t *testing.T) {
	s, contributions := EvaluateImageTyping(loadTypingCases(t), observationsByCase(typingGoldenRecords()), contract, DefaultImageTypingPolicy)
	if s.Selected != 8 || s.Attempted != 7 || s.NotRun != 1 || s.Unsupported != 0 || s.ValidPredictions != 5 || s.ContractErrors != 1 || s.CallFailures != 1 || s.Correct != 3 {
		t.Fatalf("counts = %+v", s)
	}
	if s.Attempted != s.ValidPredictions+s.ContractErrors+s.CallFailures || s.Selected != s.Attempted+s.Unsupported+s.NotRun {
		t.Error("count invariants broken")
	}
	if *s.Accuracy.Value != 3.0/8 || *s.AnsweredAccuracy.Value != 3.0/5 || *s.PassRate.Value != 3.0/8 || s.Complete {
		t.Errorf("accuracy %v answered %v pass %v complete %v", *s.Accuracy.Value, *s.AnsweredAccuracy.Value, *s.PassRate.Value, s.Complete)
	}
	want := map[string][3]int{"text": {2, 1, 1}, "receipt": {2, 1, 2}, "unsupported": {2, 1, 1}, "ambiguous": {2, 0, 1}}
	for label, w := range want {
		got := s.Types[label]
		if got.Support != w[0] || got.Correct != w[1] || got.Predicted != w[2] {
			t.Errorf("%s = %+v, want support/correct/predicted %v", label, got, w)
		}
	}
	if *s.Types["receipt"].Precision.Value != 0.5 || *s.Types["ambiguous"].Accuracy.Value != 0 || *s.Types["ambiguous"].F1.Value != 0 || *s.Types["ambiguous"].Precision.Value != 0 {
		t.Errorf("boundary stats receipt %+v ambiguous %+v", s.Types["receipt"], s.Types["ambiguous"])
	}
	// 경계 오답은 양방향 모두 혼동행렬에 남고, 답이 없는 case는 __invalid__ 열.
	if s.Confusion["receipt"]["ambiguous"] != 1 || s.Confusion["ambiguous"]["receipt"] != 1 || s.Confusion["ambiguous"][InvalidLabel] != 1 ||
		s.Confusion["text"][InvalidLabel] != 1 || s.Confusion["unsupported"][InvalidLabel] != 1 {
		t.Errorf("confusion = %v", s.Confusion)
	}
	byID := map[string]ImageTypingContribution{}
	for _, k := range contributions {
		byID[k.CaseID] = k
	}
	if k := byID["unsupported-2"]; !k.ContractError || k.Predicted || k.Quality.Outcome != NotEvaluated {
		t.Errorf("contract error = %+v", k)
	}
	if k := byID["receipt-2"]; k.Correct || k.Quality.Outcome != QualityFailed || k.Quality.Checks[0].Name != "image-type" {
		t.Errorf("boundary miss = %+v", k)
	}
}

// support 0인 유형 · 빈 선택 · adapter 미지원(skipped)은 값 없음이나 미지원으로 남고 0점이나 통과가 아님.
func TestImageTypingDenominatorsWithoutSupportOrPredictions(t *testing.T) {
	cases := loadTypingCases(t)[:2] // ambiguous-1 · ambiguous-2 (id 순)
	s, _ := EvaluateImageTyping(cases, map[string]Observation{"ambiguous-1": typed("text")}, contract, DefaultImageTypingPolicy)
	if s.Types["text"].Support != 0 || s.Types["text"].Accuracy.Availability != NotApplicable || s.Types["text"].F1.Availability != NotApplicable || *s.Types["text"].Precision.Value != 0 {
		t.Errorf("text without support = %+v", s.Types["text"])
	}
	if s.Types["receipt"].Precision.Availability != NotApplicable || len(s.MissingLabels) != 3 || *s.MacroF1.Value != 0 {
		t.Errorf("missing labels %v macro %v receipt %+v", s.MissingLabels, s.MacroF1, s.Types["receipt"])
	}
	empty, _ := EvaluateImageTyping(nil, nil, contract, DefaultImageTypingPolicy)
	if empty.Accuracy.Availability != NotApplicable || empty.AnsweredAccuracy.Availability != NotApplicable || empty.MacroF1.Availability != NotApplicable {
		t.Errorf("empty selection = %+v", empty)
	}
	skipped, _ := EvaluateImageTyping(cases, map[string]Observation{"ambiguous-1": unsupportedObservation(ImageTyping), "ambiguous-2": unsupportedObservation(ImageTyping)}, contract, DefaultImageTypingPolicy)
	if skipped.Unsupported != 2 || skipped.Attempted != 0 || skipped.Complete || *skipped.Accuracy.Value != 0 || skipped.AnsweredAccuracy.Availability != NotApplicable {
		t.Errorf("unsupported adapter = %+v", skipped)
	}
}

func TestImageTypingContractIsStrict(t *testing.T) {
	text := "x"
	cases := []struct {
		name string
		p    *Prediction
		task Task
	}{
		{"classification for typing", &Prediction{Classification: &ClassificationPrediction{Category: "receipt", Facts: []ClassificationFact{}, SuggestedAction: "none", Confidence: "high"}}, ImageTyping},
		{"typing with text", &Prediction{ImageTyping: &ImageTypingPrediction{ImageType: "text"}, Text: &text}, ImageTyping},
		{"outside the vocabulary", &Prediction{ImageTyping: &ImageTypingPrediction{ImageType: "document"}}, ImageTyping},
		{"typing on a classification case", &Prediction{ImageTyping: &ImageTypingPrediction{ImageType: "text"}}, ImageClassification},
		{"typing on a text case", &Prediction{ImageTyping: &ImageTypingPrediction{ImageType: "text"}, Text: &text}, TextExtraction},
	}
	for _, c := range cases {
		if err := c.p.validate(c.task, Completed, contract); err == nil {
			t.Errorf("%s: accepted", c.name)
		}
	}
	if err := (&Prediction{ImageTyping: &ImageTypingPrediction{ImageType: "unsupported"}}).validate(ImageTyping, Completed, contract); err != nil {
		t.Errorf("product label unsupported is a valid answer: %v", err)
	}
	if err := (Expected{ImageTyping: &ImageTypingExpected{ImageType: "document"}}).Validate(ImageTyping, contract); err == nil {
		t.Error("gold outside the vocabulary accepted")
	}
	if err := (Expected{ImageTyping: &ImageTypingExpected{ImageType: "text"}}).Validate(ImageClassification, contract); err == nil {
		t.Error("typing gold on a classification case accepted")
	}
	noTyping := contract
	noTyping.ImageTypes, noTyping.TypingHash = nil, ""
	if err := (Expected{ImageTyping: &ImageTypingExpected{ImageType: "text"}}).Validate(ImageTyping, noTyping); err == nil {
		t.Error("typing gold checked without the production typing contract")
	}
	v := typingVariant("tv")
	v.ExpectedContractHash = contract.Hash
	if err := v.Validate(contract); err == nil || !strings.Contains(err.Error(), "image-typing") {
		t.Errorf("typing variant with the classification hash: %v", err)
	}
	if err := typingVariant("tv").Validate(contract); err != nil {
		t.Error(err)
	}
}

func TestImageTypingReplayRecords(t *testing.T) {
	dir := t.TempDir()
	write := func(lines ...string) string {
		path := filepath.Join(dir, "p.jsonl")
		_ = os.WriteFile(path, []byte(strings.Join(lines, "\n")+"\n"), 0o644)
		return path
	}
	good := write(
		`{"variantId":"tv","caseId":"text-1","imageType":"text"}`,
		`{"variantId":"tv","caseId":"text-1","trial":2,"status":"failed","failure":{"class":"contract","kind":"contract","message":"imageType is outside the vocabulary"}}`,
	)
	fixture, err := LoadReplayFixture(good, ImageTyping, contract)
	if err != nil {
		t.Fatal(err)
	}
	if obs, _ := fixture.Lookup("tv", "text-1", 1); obs.ImageTyping.ImageType != "text" || obs.Result != nil {
		t.Errorf("observation = %+v", obs)
	}
	if obs, _ := fixture.Lookup("tv", "text-1", 2); obs.Status != Failed || obs.Failure.Class != ContractError || obs.ImageTyping != nil {
		t.Errorf("contract failure = %+v", obs)
	}
	rejects := map[string][]string{
		"outside the typing contract": {`{"variantId":"tv","caseId":"text-1","imageType":"document"}`},
		"carries imageType only":      {`{"variantId":"tv","caseId":"text-1","imageType":"text","prediction":{"category":"other","facts":[],"suggestedAction":"none","confidence":"low"}}`},
		"a completed record has":      {`{"variantId":"tv","caseId":"text-1"}`},
		"unknown field":               {`{"variantId":"tv","caseId":"text-1","imageType":"text","confidence":"high"}`},
		"repeats tv/text-1/1":         {`{"variantId":"tv","caseId":"text-1","imageType":"text"}`, `{"variantId":"tv","caseId":"text-1","imageType":"receipt"}`},
		"belongs to image-typing":     {`{"variantId":"tv","caseId":"x","prediction":{"category":"other","facts":[],"suggestedAction":"none","confidence":"low"},"imageType":"text"}`},
	}
	for want, lines := range rejects {
		task := ImageTyping
		if want == "belongs to image-typing" {
			task = ImageClassification
		}
		if _, err := LoadReplayFixture(write(lines...), task, contract); err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%s: %v", want, err)
		}
	}
}

// 계약 label hash는 task마다 따로이고, 분류 hash는 이전 run과 같음(기존 golden metadata와 대조).
func TestLabelHashIsPerTask(t *testing.T) {
	var meta RunMetadata
	if err := json.Unmarshal(read(t, "testdata/artifacts/replay-golden/metadata.json"), &meta); err != nil {
		t.Fatal(err)
	}
	if labelHash(ImageClassification, contract) != meta.LabelContractHash || labelHash(TextExtraction, contract) != meta.LabelContractHash {
		t.Error("classification label hash changed")
	}
	if labelHash(ImageTyping, contract) == meta.LabelContractHash {
		t.Error("typing shares the classification label hash")
	}
}

// replay → cases.jsonl · summary.json · summary.md golden과, 같은 dataset 두 run의 비교 golden.
func TestImageTypingGoldens(t *testing.T) {
	run := replayTyping(t, t.TempDir(), "typing-golden", typingGoldenRecords())
	matchRunGolden(t, "testdata/artifacts/typing-golden", run.Dir())
	md := string(read(t, "testdata/artifacts/typing-golden/summary.md"))
	for _, want := range []string{"| accuracy | 0.3750 | 8 selected |", "| answered accuracy | 0.6000 | 5 valid predictions |", "| receipt | 2 | 1 | 0.5000 | 2 | 0.5000 |", "| ambiguous | 0 | 1 | 0 | 0 | 1 |"} {
		if !strings.Contains(md, want) {
			t.Errorf("summary.md lacks %q:\n%s", want, md)
		}
	}
	if strings.Contains(md, "confidence") || strings.Contains(md, "category accuracy") {
		t.Error("typing summary carries classification columns")
	}

	// 비교는 두 run이 모두 끝나야 함. 후보는 receipt-2 경계를 고치고 text-1을 망침.
	root := t.TempDir()
	complete := typingGoldenRecords()
	complete["tv/ambiguous-2"] = typed("receipt")
	base := replayTyping(t, root, "typing-base", complete)
	fixed := typingGoldenRecords()
	fixed["tv/ambiguous-2"] = typed("receipt")
	fixed["tv/receipt-2"], fixed["tv/text-1"] = typed("receipt"), typed("unsupported")
	cand := replayTyping(t, root, "typing-cand", fixed)
	cmp := compareDirs(t, base.Dir(), cand.Dir(), "typing-pair", "tv")
	if !cmp.Comparable || len(cmp.Labels) != 4 || cmp.Labels[1].Label != "receipt" {
		t.Fatalf("comparison = %+v", cmp)
	}
	matchComparisonGolden(t, "typing-pair", cmp)
	encoded, _ := json.Marshal(cmp.Cases)
	if !bytes.Contains(encoded, []byte(`imageType unsupported`)) || !bytes.Contains(encoded, []byte(`"newlyFailed":[{"caseId":"text-1"`)) {
		t.Errorf("case diffs = %s", encoded)
	}
}
