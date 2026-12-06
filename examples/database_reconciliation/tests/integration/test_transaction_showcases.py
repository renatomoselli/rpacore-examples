from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import rpacore
from rpacore import Status, list_transactions, query_transactions

import main as reconciliation_main


def _run_two_payment_main(tmp_path, monkeypatch) -> Path:
    db_path = tmp_path / "rpacore.db"
    internal_csv = tmp_path / "internal.csv"
    bank_csv = tmp_path / "bank.csv"
    report_file = tmp_path / "output" / "report.csv"
    internal_csv.write_text(
        "payment_id,date,reference,amount,vendor\n"
        "PAY-1,2024-04-01,INV-1,100.00,Vendor A\n"
        "PAY-2,2024-04-02,INV-2,200.00,Vendor B\n",
        encoding="utf-8",
    )
    bank_csv.write_text(
        "posted_date,reference,amount,description\n"
        "2024-04-01,INV-1,100.00,ACH Vendor A\n"
        "2024-04-02,INV-2,250.00,ACH Vendor B\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(reconciliation_main, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        reconciliation_main,
        "load_config",
        lambda _path, *, require_file: {
            "max_retries": 0,
            "log_level": "WARNING",
            "transaction_db_path": str(db_path),
            "internal_records_csv": str(internal_csv),
            "bank_statement_csv": str(bank_csv),
            "report_file": str(report_file),
        },
    )
    with pytest.raises(SystemExit) as exc_info:
        reconciliation_main.main()
    assert exc_info.value.code == 1
    return db_path


def test_transaction_list_filters_by_status_and_reference(tmp_path, monkeypatch):
    db_path = _run_two_payment_main(tmp_path, monkeypatch)

    failed_page = query_transactions(str(db_path), statuses=[Status.FAILED])
    assert [tx.reference for tx in failed_page.transactions] == ["payment-PAY-2"]
    assert all(tx.status == Status.FAILED for tx in failed_page.transactions)

    by_reference = query_transactions(str(db_path), reference="payment-PAY-1")
    assert [tx.reference for tx in by_reference.transactions] == ["payment-PAY-1"]
    assert by_reference.transactions[0].status == Status.SUCCESSFUL

    combined = query_transactions(
        str(db_path), statuses=[Status.SUCCESSFUL], reference="payment-PAY-2"
    )
    assert combined.transactions == ()

    failed_full = list_transactions(str(db_path), status=Status.FAILED)
    assert [tx.reference for tx in failed_full] == ["payment-PAY-2"]
    assert failed_full[0].metadata["reconciliation_status"] == "amount_mismatch"

    failed_readonly = list_transactions(str(db_path), status=Status.FAILED, readonly=True)
    assert [tx.reference for tx in failed_readonly] == ["payment-PAY-2"]


def test_single_transaction_export_returns_one_record(tmp_path, monkeypatch):
    db_path = _run_two_payment_main(tmp_path, monkeypatch)
    page = query_transactions(str(db_path), reference="payment-PAY-1")
    assert len(page.transactions) == 1
    transaction_id = page.transactions[0].id

    # package_root is the import root: the parent directory of the rpacore package.
    package_root = Path(rpacore.__file__).resolve().parent.parent
    env = os.environ.copy()
    existing_python_path = env.get("PYTHONPATH")
    env["PYTHONPATH"] = (
        str(package_root)
        if existing_python_path is None
        else str(package_root) + os.pathsep + existing_python_path
    )

    def export(tid: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "rpacore.cli",
                "transaction",
                "export",
                "--db",
                str(db_path),
                "--transaction-id",
                tid,
                "--format",
                "json",
            ],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    result = export(transaction_id)

    assert result.returncode == 0, result.stderr or result.stdout
    payload = json.loads(result.stdout)
    assert payload["export_format_version"] == 2
    assert len(payload["transactions"]) == 1
    record = payload["transactions"][0]
    assert record["id"] == transaction_id
    assert record["reference"] == "payment-PAY-1"
    assert record["status"] == "successful"
    assert record["metadata"]["payment_id"] == "PAY-1"
    assert record["metadata"]["reconciliation_status"] == "matched"

    # Unknown id: the CLI reports an error and writes no export record at all.
    missing = export("nonexistent-transaction-id-999999")
    assert missing.returncode == 1, missing.stderr or missing.stdout
    assert missing.stdout.strip() == ""
    assert "payment-PAY-1" not in missing.stdout
