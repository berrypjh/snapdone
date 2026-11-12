package processing

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"slices"
)

// 분류기가 모델에 강제하는 계약의 읽기 전용 묘사. 평가가 enum · 지시 · schema를 베끼지 않고 여기서 읽음.
type Contract struct {
	Instructions string
	Request      string
	Schema       map[string]any
	Categories   []string
	Actions      []string
	Confidence   []string
	// Instructions · Request · Schema JSON의 sha256 hex. 지시나 schema가 바뀌면 달라짐.
	Hash string
}

// 계약의 복사본. 돌려준 값을 바꿔도 분류기가 쓰는 원본에는 영향 없음.
func DescribeContract() Contract {
	schema := resultSchema()
	encoded, err := json.Marshal(schema)
	if err != nil {
		panic("processing: result schema is not JSON: " + err.Error())
	}
	sum := sha256.Sum256([]byte(instructions + "\x00" + request + "\x00" + string(encoded)))
	return Contract{
		Instructions: instructions,
		Request:      request,
		Schema:       schema,
		Categories:   slices.Clone(categories),
		Actions:      slices.Clone(actions),
		Confidence:   slices.Clone(confidence),
		Hash:         hex.EncodeToString(sum[:]),
	}
}

// 유형 판단(Typer)이 모델에 강제하는 계약의 읽기 전용 묘사. 분류 계약(Contract)과 따로 두어 분류 hash가 바뀌지 않음.
type TypingContract struct {
	Instructions string
	Request      string
	Schema       map[string]any
	// imageType 허용 값. 순서는 production 목록 그대로.
	Labels []string
	// Instructions · Request · Schema JSON의 sha256 hex.
	Hash string
}

// 유형 판단 계약의 복사본. 돌려준 값을 바꿔도 Typer가 쓰는 원본에는 영향 없음.
func DescribeTypingContract() TypingContract {
	schema := typingSchema()
	encoded, err := json.Marshal(schema)
	if err != nil {
		panic("processing: typing schema is not JSON: " + err.Error())
	}
	sum := sha256.Sum256([]byte(typingInstructions + "\x00" + typingRequest + "\x00" + string(encoded)))
	return TypingContract{
		Instructions: typingInstructions,
		Request:      typingRequest,
		Schema:       schema,
		Labels:       slices.Clone(typings),
		Hash:         hex.EncodeToString(sum[:]),
	}
}
