"""RPA Core v0.4 queue showcases: read-only inspection and redelivery delay."""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import time
from pathlib import Path

from rpacore import (
    Engine,
    EnvCredentialProvider,
    QueueAttemptOutcome,
    QueueItem,
    QueueStatus,
    SqliteQueue,
    SystemException,
    get_queue_item,
    query_queue_attempts,
    query_queue_items,
    query_queue_poison_events,
    run_queue_loop,
)

from main import build_transaction, scan_inbox
from steps.move_file import MoveFile


def _workflow_config(tmp_path: Path, *, queue_max_retries: int = 0) -> dict[str, object]:
    # No queue retry_delay key: the v0.4 default delay (1 second) applies.
    return {
        "max_retries": 0,
        "log_level": "WARNING",
        "transaction_db_path": str(tmp_path / "rpacore.db"),
        "inbox_dir": str(tmp_path / "inbox"),
        "done_dir": str(tmp_path / "done"),
        "failed_dir": str(tmp_path / "failed"),
        "master_csv": str(tmp_path / "output" / "master.csv"),
        "queue": {
            "db_path": str(tmp_path / "queue.db"),
            "lease_timeout": 30,
            "max_retries": queue_max_retries,
        },
    }


def _run_loop(queue: SqliteQueue, config: dict[str, object], worker_id: str):
    return run_queue_loop(
        queue,
        Engine(max_retries=0),
        build_transaction,
        config,
        EnvCredentialProvider(),
        worker_id=worker_id,
        transaction_db_path=str(config["transaction_db_path"]),
    )


def test_queue_inspection_lists_and_shows_seeded_item(tmp_path):
    config = _workflow_config(tmp_path)
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    source = inbox / "invalid.csv"
    source.write_text(
        "branch_id,date,revenue,headcount\n205,2024-03-01,8950.00,0\n",
        encoding="utf-8",
    )
    queue = SqliteQueue(config["queue"])
    assert scan_inbox(config, queue) == 1
    db_path = str(tmp_path / "queue.db")

    page = query_queue_items(db_path)
    assert [item.reference for item in page.records] == ["branch-report-invalid"]
    seeded = page.records[0]
    assert seeded.status == QueueStatus.PENDING
    single = get_queue_item(seeded.id, db_path)
    assert single == seeded
    assert single.payload["file_path"] == str(source)
    assert query_queue_attempts(db_path, item_id=seeded.id).records == ()
    assert query_queue_poison_events(db_path, item_id=seeded.id).records == ()
    # The inspection queries are read-only: reading again sees the same item.
    assert query_queue_items(db_path).records == page.records

    summary = _run_loop(queue, config, "inspection-worker")
    assert summary.completed == 0
    assert summary.terminal_failed == 1

    failed = get_queue_item(seeded.id, db_path)
    assert failed.status == QueueStatus.FAILED
    assert query_queue_items(db_path, statuses=[QueueStatus.FAILED]).records == (failed,)
    assert query_queue_items(db_path, statuses=[QueueStatus.PENDING]).records == ()
    attempts = query_queue_attempts(db_path, item_id=seeded.id).records
    assert len(attempts) == 1
    assert attempts[0].item_id == seeded.id
    assert attempts[0].outcome == QueueAttemptOutcome.FAILED
    assert attempts[0].claimed_by == "inspection-worker"
    assert attempts[0].finished_at is not None

    missing_id = f"{seeded.id}-999999"
    assert get_queue_item(missing_id, db_path) is None
    assert query_queue_attempts(db_path, item_id=missing_id).records == ()
    assert query_queue_poison_events(db_path, item_id=missing_id).records == ()


def test_redelivery_delay_completes_on_later_invocation(tmp_path, monkeypatch):
    config = _workflow_config(tmp_path, queue_max_retries=1)
    master_csv = tmp_path / "output" / "master.csv"
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    source = inbox / "retry.csv"
    source_bytes = b"branch_id,date,revenue,headcount\n101,2024-03-01,100.00,2\n"
    source.write_bytes(source_bytes)
    queue = SqliteQueue(config["queue"])
    item = QueueItem(reference="branch-report-retry", payload={"file_path": str(source)})
    assert queue.add_once(item)

    def fail_move(self, ctx):
        raise SystemException("injected move failure", action=self.name)

    original_execute = MoveFile.execute
    monkeypatch.setattr(MoveFile, "execute", fail_move)

    # A run drains only eligible work. The retry is scheduled for later, so
    # this invocation returns after one attempt; a zero delay would reclaim
    # the item in the same run and fail it terminally.
    first = _run_loop(queue, config, "first")
    assert first.processed == 1
    assert first.completed == 0
    assert first.retry_scheduled == 1
    assert first.terminal_failed == 0
    pending = queue.get_item(item.id)
    assert pending.status == QueueStatus.PENDING
    attempts = query_queue_attempts(queue.db_path, item_id=item.id).records
    assert len(attempts) == 1
    delay_seconds = (pending.available_at - attempts[0].finished_at).total_seconds()
    assert 0.9 <= delay_seconds <= 2.5
    assert source.exists()
    first_master = master_csv.read_bytes()

    remaining = (pending.available_at - datetime.now(timezone.utc)).total_seconds()
    time.sleep(min(max(remaining, 0.0) + 0.05, 2.0))
    monkeypatch.setattr(MoveFile, "execute", original_execute)
    second = _run_loop(queue, config, "second")

    assert second.processed == 1
    assert second.completed == 1
    assert second.failed == 0
    assert queue.get_item(item.id).status == QueueStatus.SUCCESSFUL
    assert master_csv.read_bytes() == first_master
    with master_csv.open("r", encoding="utf-8", newline="") as handle:
        assert len(list(csv.DictReader(handle))) == 1
    assert (tmp_path / "done" / source.name).read_bytes() == source_bytes
    assert not source.exists()
