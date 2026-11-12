"""notebook 정책: 활성 notebook은 셋이고 출력 없이 커밋한다. 새 kernel에서 공급자 호출 0회로 돈다.

실행 테스트는 notebook 앞에 Python socket 연결을 막고 세는 셀을 넣는다. 공급자 SDK와 urllib은 이 연결을 쓰고,
Jupyter kernel의 IPC는 libzmq라 막히지 않는다. 설정 셀(`parameters` 태그) 바로 뒤에 출력 위치를 임시 디렉터리로 바꾸는 셀을 넣는다.
"""

import json
import shutil
from pathlib import Path

import nbformat
import pytest
from nbclient import NotebookClient

NOTEBOOK_DIR = Path(__file__).resolve().parents[1] / "notebooks"
ACTIVE = ["01_classification.ipynb", "02_extraction.ipynb", "03_translation.ipynb"]
NOTEBOOKS = [NOTEBOOK_DIR / name for name in ACTIVE]
BASE_IDS = {"01_classification.ipynb": "lab-typing", "02_extraction.ipynb": "lab-extraction", "03_translation.ipynb": "lab-translation"}

GUARD = """
import socket
_blocked = []
def _deny(*args, **kwargs):
    _blocked.append(repr(args[1:2]))
    raise ConnectionRefusedError("provider transport blocked by the notebook test")
socket.socket.connect = _deny
socket.create_connection = _deny
"""
CHECK = 'assert _blocked == [], f"network attempts: {_blocked}"'


def test_only_the_three_active_notebooks_exist():
    # JupyterLab 자동 저장본(.ipynb_checkpoints, git 제외)은 커밋 대상이 아니다.
    found = sorted(str(p.relative_to(NOTEBOOK_DIR)) for p in NOTEBOOK_DIR.rglob("*.ipynb") if ".ipynb_checkpoints" not in p.parts)
    assert found == ACTIVE


@pytest.mark.parametrize("path", NOTEBOOKS, ids=lambda p: p.name)
def test_committed_notebook_has_no_outputs(path: Path):
    notebook = nbformat.read(path, as_version=4)
    for cell in notebook.cells:
        if cell.cell_type == "code":
            assert cell.outputs == [], f"{path.name} has outputs in a committed cell; clear them before committing"
            assert cell.execution_count is None
    assert sum("parameters" in c.metadata.get("tags", []) for c in notebook.cells) == 1


def execute(path: Path, override: str) -> None:
    notebook = nbformat.read(path, as_version=4)
    cells = [nbformat.v4.new_code_cell(GUARD)]
    for cell in notebook.cells:
        cells.append(cell)
        if "parameters" in cell.metadata.get("tags", []):
            cells.append(nbformat.v4.new_code_cell(override))
    cells.append(nbformat.v4.new_code_cell(CHECK))
    notebook.cells = cells
    NotebookClient(notebook, kernel_name="python3", timeout=180, resources={"metadata": {"path": str(path.parent)}}).execute()


@pytest.mark.parametrize("path", NOTEBOOKS, ids=lambda p: p.name)
def test_notebook_runs_twice_then_reads_back_without_a_provider(path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    out, results = tmp_path / "out", tmp_path / "results"
    where = f"OUT = Path({str(out)!r}); RESULTS = Path({str(results)!r})"
    base = BASE_IDS[path.name]
    execute(path, where)
    execute(path, where)
    assert sorted(p.name for p in out.iterdir()) == [base, f"{base}-2"], "Run All again makes a new run and keeps the first"
    execute(path, f"{where}; ACTION = 'read'; READ_RUN_ID = {base!r}")
    assert sorted(p.name for p in out.iterdir()) == [base, f"{base}-2"], "reading writes nothing"
    execute(path, f"{where}; MODE = 'dry-run'")
    assert not results.exists(), "the lab never writes Go results"


def test_classification_notebook_handles_an_empty_selection(tmp_path: Path):
    path = NOTEBOOK_DIR / "01_classification.ipynb"
    execute(path, f"OUT = Path({str(tmp_path)!r}); CASE_IDS = []")
    assert (tmp_path / "lab-typing" / "plan.json").is_file()


@pytest.mark.skipif(shutil.which("go") is None, reason="go toolchain not installed")
def test_classification_notebook_reads_go_scores_after_replay(tmp_path: Path):
    """fixture 답 → Go replay(RUN_GO_REPLAY) → Go cases · summary → 같은 notebook에서 정확도 · 혼동행렬 · 오분류를 읽는다."""
    path = NOTEBOOK_DIR / "01_classification.ipynb"
    where = f"OUT = Path({str(tmp_path / 'out')!r}); RESULTS = Path({str(tmp_path / 'results')!r})"
    execute(path, f"{where}; RUN_GO_REPLAY = True")
    scored = sorted(p.name for p in (tmp_path / "results").iterdir() if p.name != "comparisons")
    assert scored == ["lab-typing-typing-rule-always-text", "lab-typing-typing-smoke-image-typing"]
    assert list((tmp_path / "results" / "comparisons").glob("*/comparison.json")), "the candidate comparison section runs Go compare"
    assert all((tmp_path / "results" / run / "summary.json").is_file() for run in scored)
    execute(path, f"{where}; ACTION = 'read'; READ_RUN_ID = 'lab-typing'")


@pytest.mark.skipif(shutil.which("go") is None, reason="go toolchain not installed")
def test_extraction_notebook_reads_ocr_and_field_scores_after_replay(tmp_path: Path):
    """OCR · 원문 + 필드 smoke 답 → Go replay → 같은 notebook에서 OCR 지표 · 필드 지표 · 사례별 metric을 읽는다."""
    path = NOTEBOOK_DIR / "02_extraction.ipynb"
    where = f"OUT = Path({str(tmp_path / 'out')!r}); RESULTS = Path({str(tmp_path / 'results')!r})"
    execute(path, f"{where}; RUN_GO_REPLAY = True")
    scored = sorted(p.name for p in (tmp_path / "results").iterdir() if p.name != "comparisons")
    assert scored == ["lab-extraction-ocr-fields-smoke-ocr-fields", "lab-extraction-ocr-rule-empty-text", "lab-extraction-ocr-smoke-ocr"]
    assert list((tmp_path / "results" / "comparisons").glob("*/comparison.json")), "the candidate comparison section runs Go compare"


def test_translation_notebook_links_a_saved_ocr_run_from_another_kernel(tmp_path: Path):
    """02를 한 kernel에서 저장하고, 03을 새 kernel에서 그 run id만으로 잇는다. 메모리 변수를 넘기지 않는다."""
    out = tmp_path / "out"
    execute(NOTEBOOK_DIR / "02_extraction.ipynb", f"OUT = Path({str(out)!r}); RESULTS = Path({str(tmp_path / 'results')!r})")
    execute(NOTEBOOK_DIR / "03_translation.ipynb", f"OUT = Path({str(out)!r}); RESULTS = Path({str(tmp_path / 'results')!r}); STEPS = ('translation', 'chain'); UPSTREAM_RUN_ID = 'lab-extraction'")
    plan = json.loads((out / "lab-translation" / "plan.json").read_text(encoding="utf-8"))
    chain = next(s for s in plan["steps"] if s["name"] == "chain")
    assert chain["upstream"]["runId"] == "lab-extraction" and chain["upstream"]["mismatches"] == {}
