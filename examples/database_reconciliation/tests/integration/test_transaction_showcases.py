"""RPA Core v0.4 transaction read showcases over a real reconciliation run."""

from __future__ import annotations

import json
import os
import subprocess
import sys

from rpacore import Status, list_transactions, query_transactions

from tests.conftest import RPACORE_IMPORT_ROOT, SUBPROCESS_TIMEOUT_SECONDS

TWO_PAYMENTS_INTERNAL = (
    "payment_id,date,reference,amount,vendor\n"
    "PAY-1,2024-04-01,INV-1,100.00,Vendor A\n"
    "PAY-2,2024-04-02,INV-2,200.00,Vendor B\n"
)
PAY_2_MISMATCHED_BANK = (
    "posted_date,reference,amount,description\n"
    "2024-04-01,INV-1,100.00,ACH Vendor A\n"
    "2024-04-02,INV-2,250.00,ACH Vendor B\n"
)


def _run_with_one_discrepancy(run_reconciliation) -> str:
    """Run the shipped entrypoint so PAY-1 matches and PAY-2 fails; return the database path."""
    project, completed, _report_file = run_reconciliation(
        internal=TWO_PAYMENTS_INTERNAL, bank=PAY_2_MISMATCHED_BANK
    )
    assert completed.returncode == 1, completed.stderr
    return str(project / "rpacore.db")


def _export(db_path: str, transaction_id: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(RPACORE_IMPORT_ROOT), env.get("PYTHONPATH", "")])
    )
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "rpacore.cli",
            "transaction",
            "export",
            "--db",
            db_path,
            "--transaction-id",
            transaction_id,
            "--format",
            "json",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
    )


def test_transaction_list_filters_by_status_and_reference(run_reconciliation):
    db_path = _run_with_one_discrepancy(run_reconciliation)

    failed_page = query_transactions(db_path, statuses=[Status.FAILED])
    assert [tx.reference for tx in failed_page.transactions] == ["payment-PAY-2"]

    by_reference = query_transactions(db_path, reference="payment-PAY-1")
    assert [tx.reference for tx in by_reference.transactions] == ["payment-PAY-1"]
    assert by_reference.transactions[0].status == Status.SUCCESSFUL

    combined = query_transactions(
        db_path, statuses=[Status.SUCCESSFUL], reference="payment-PAY-2"
    )
    assert combined.transactions == ()

    failed_full = list_transactions(db_path, status=Status.FAILED)
    assert [tx.reference for tx in failed_full] == ["payment-PAY-2"]
    assert failed_full[0].metadata["reconciliation_status"] == "amount_mismatch"

    failed_readonly = list_transactions(db_path, status=Status.FAILED, readonly=True)
    assert [tx.reference for tx in failed_readonly] == ["payment-PAY-2"]


def test_single_transaction_export_returns_one_record(run_reconciliation):
    db_path = _run_with_one_discrepancy(run_reconciliation)
    (matched,) = query_transactions(db_path, reference="payment-PAY-1").transactions

    result = _export(db_path, matched.id)

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["export_format_version"] == 2
    (record,) = payload["transactions"]
    assert record["id"] == matched.id
    assert record["reference"] == "payment-PAY-1"
    assert record["status"] == "successful"
    assert record["metadata"]["payment_id"] == "PAY-1"
    assert record["metadata"]["reconciliation_status"] == "matched"

    # An unknown id is an error and writes no export record at all.
    missing = _export(db_path, "nonexistent-transaction-id-999999")
    assert missing.returncode == 1, missing.stderr
    assert missing.stdout == ""
