from __future__ import annotations

import json
from pathlib import Path

import pytest

import main as checkpoint_main


def test_failed_report_record_carries_exception_category(
    monkeypatch: pytest.MonkeyPatch,
    sample_checkpoint_path: Path,
    sample_db_path: Path,
) -> None:
    config = {
        "max_retries": 0,
        "log_level": "WARNING",
        "transaction_db_path": str(sample_db_path),
        "checkpoint_path": str(sample_checkpoint_path),
        "fail_on_first_run": True,
    }
    monkeypatch.setattr(checkpoint_main, "PROJECT_ROOT", sample_db_path.parent)
    monkeypatch.setattr(checkpoint_main, "load_config", lambda path, *, require_file: dict(config))

    checkpoint_main.main()

    reports = list((sample_db_path.parent / "reports").glob("*.report-v2.json"))
    failed_path = next(path for path in reports if ".failed." in path.name)
    failed = json.loads(failed_path.read_text(encoding="utf-8"))

    assert failed["report_format_version"] == 3
    steps_by_name = {step["name"]: step for step in failed["steps"]}
    assert steps_by_name["save_state"]["exceptions"] == []
    fail_exceptions = steps_by_name["fail_task"]["exceptions"]
    assert len(fail_exceptions) == 1
    assert fail_exceptions[0]["type"] == "SystemException"
    assert fail_exceptions[0]["category"] == "system"
    assert fail_exceptions[0]["message"] == "Simulated failure on first run"
