import json
from pathlib import Path
import runpy
from zipfile import ZipFile

import pytest

from app.core.config import get_settings


RUNNER_PATH = Path(__file__).resolve().parents[2] / "examples/semester-acceptance/run_qa_acceptance.py"


def test_acceptance_saves_failure_and_exits_nonzero_when_model_initialization_fails(
    client, monkeypatch, tmp_path,
):
    runner = runpy.run_path(str(RUNNER_PATH))
    archive = tmp_path / "acceptance.zip"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("shipping.py", "def delivery_fee_yuan():\n    return 15\n")
    definitions = {
        "supported_questions": [{"id": 1, "question": "delivery fee yuan", "must_have_evidence": True}],
        "insufficient_questions": [],
    }
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_enabled", "model")
    monkeypatch.setattr(settings, "llm_api_key", "test-only")

    def fail_initialization(*args, **kwargs):
        raise RuntimeError("private initialization detail")

    monkeypatch.setattr(runner["ControlledProvider"], "__init__", fail_initialization)
    result = runner["run"](client, archive, definitions, controlled=True)
    output = tmp_path / "result.json"
    assert runner["write_report"](output, result) == 1
    saved = json.loads(output.read_text(encoding="utf-8"))
    assert saved["verdict"] == "failed"
    assert saved["model_attempts"] == 1
    assert saved["model_calls"] == saved["model_successes"] == 0
    row = saved["rows"][0]
    assert row["status"] == "failed" and row["history_restored"]
    assert row["retrieval"] and row["sent_evidence"] == []
    assert "private initialization detail" not in output.read_text(encoding="utf-8")


@pytest.mark.parametrize(("valid", "verdict", "exit_code"), [(12, "pending", 2), (11, "failed", 1)])
def test_real_acceptance_requires_manual_scoring_when_the_threshold_is_reachable(valid, verdict, exit_code):
    runner = runpy.run_path(str(RUNNER_PATH))
    report = runner["new_report"](False)
    report.update(
        model_attempts=15, model_calls=15, model_successes=15, total_history_records=20,
        history_records=20, diagnostic_history_records=0,
        rows=(
            [{"status": "answered", "verdict": "pending", "issues": []}] * valid
            + [{"status": "failed", "verdict": "failed", "issues": ["无效引用"]}] * (15 - valid)
            + [{"status": "insufficient_evidence", "verdict": "passed", "issues": []}] * 5
        ),
    )
    runner["_finish_report"](report, 5, controlled=False, model_ready=True)
    assert report["protocol_valid_supported"] == valid
    assert report["explicit_refusals"] == 5
    assert (report["verdict"], report["exit_code"]) == (verdict, exit_code)
    assert report["real_model_acceptance"] == "pending"
