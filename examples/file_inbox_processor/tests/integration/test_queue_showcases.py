from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import time
from pathlib import Path
from threading import Event
from typing import NamedTuple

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


class _Workflow(NamedTuple):
    config: dict[str, object]
    inbox: Path
    queue_db_path: Path
    master_csv: Path


def _workflow(tmp_path: Path, *, queue_max_retries: int = 0) -> _Workflow:
    inbox = tmp_path / "inbox"
    queue_db_path = tmp_path / "queue.db"
    master_csv = tmp_path / "output" / "master.csv"
    config: dict[str, object] = {
        "max_retries": 0,
        "log_level": "WARNING",
        "transaction_db_path": str(tmp_path / "rpacore.db"),
        "inbox_dir": str(inbox),
        "done_dir": str(tmp_path / "done"),
        "failed_dir": str(tmp_path / "failed"),
        "master_csv": str(master_csv),
        "queue": {
            "db_path": str(queue_db_path),
            "lease_timeout": 30,
            "max_retries": queue_max_retries,
        },
    }
    return _Workflow(config, inbox, queue_db_path, master_csv)


def _run_loop(queue: SqliteQueue, config: dict[str, object], worker_id: str, **kwargs):
    return run_queue_loop(
        queue,
        Engine(max_retries=0),
        build_transaction,
        config,
        EnvCredentialProvider(),
        worker_id=worker_id,
        transaction_db_path=str(config["transaction_db_path"]),
        **kwargs,
    )


def test_queue_inspection_lists_and_shows_seeded_item(tmp_path):
    workflow = _workflow(tmp_path)
    config = workflow.config
    inbox = workflow.inbox
    queue_db_path = workflow.queue_db_path
    inbox.mkdir()
    source = inbox / "invalid.csv"
    source.write_text(
        "branch_id,date,revenue,headcount\n205,2024-03-01,8950.00,0\n",
        encoding="utf-8",
    )
    queue = SqliteQueue(config["queue"])
    assert scan_inbox(config, queue) == 1
    db_path = str(queue_db_path)

    page = query_queue_items(db_path)
    assert [item.reference for item in page.records] == ["branch-report-invalid"]
    seeded = page.records[0]
    assert seeded.status == QueueStatus.PENDING
    single = get_queue_item(seeded.id, db_path)
    assert single is not None
    assert single.payload["file_path"] == str(source)
    assert query_queue_attempts(db_path, item_id=seeded.id).records == ()
    assert query_queue_poison_events(db_path, item_id=seeded.id).records == ()
    # Read-only proxy: inspection queries must not have mutated the item.
    refetched = get_queue_item(seeded.id, db_path)
    assert refetched is not None
    assert refetched.status == QueueStatus.PENDING

    summary = _run_loop(queue, config, "inspection-worker")
    assert summary.completed == 0
    assert summary.terminal_failed == 1

    after = get_queue_item(seeded.id, db_path)
    assert after is not None
    assert after.status == QueueStatus.FAILED
    attempts = query_queue_attempts(db_path, item_id=seeded.id)
    assert len(attempts.records) == 1
    assert attempts.records[0].item_id == seeded.id
    assert attempts.records[0].outcome == QueueAttemptOutcome.FAILED
    assert attempts.records[0].claimed_by == "inspection-worker"
    assert attempts.records[0].finished_at is not None
    missing_id = f"{seeded.id}-999999"
    assert get_queue_item(missing_id, db_path) is None
    assert query_queue_attempts(db_path, item_id=missing_id).records == ()
    assert query_queue_poison_events(db_path, item_id=missing_id).records == ()
    failed_page = query_queue_items(db_path, statuses=[QueueStatus.FAILED])
    assert [item.id for item in failed_page.records] == [seeded.id]
    assert query_queue_items(db_path, statuses=[QueueStatus.PENDING]).records == ()


def test_redelivery_delay_completes_on_later_invocation(tmp_path, monkeypatch):
    workflow = _workflow(tmp_path, queue_max_retries=1)
    config = workflow.config
    inbox = workflow.inbox
    master_csv = workflow.master_csv
    inbox.mkdir()
    source = inbox / "retry.csv"
    source_bytes = b"branch_id,date,revenue,headcount\n101,2024-03-01,100.00,2\n"
    source.write_bytes(source_bytes)
    # No retry_delay key: the queue default delay (1 second) applies.
    queue = SqliteQueue(config["queue"])
    item = QueueItem(reference="branch-report-retry", payload={"file_path": str(source)})
    assert queue.add_once(item)

    def fail_move(self, ctx):
        raise SystemException("injected move failure", action=self.name)

    original_execute = MoveFile.execute
    monkeypatch.setattr(MoveFile, "execute", fail_move)
    stop = Event()
    first_run_start = datetime.now(timezone.utc)
    first = _run_loop(
        queue, config, "first", after_item=lambda *_args: stop.set(), stop_event=stop
    )
    pending = queue.get_item(item.id)
    assert first.processed == 1
    assert first.completed == 0
    assert first.retry_scheduled == 1
    assert pending is not None
    assert pending.status == QueueStatus.PENDING
    assert pending.available_at is not None
    # available_at is an aware UTC datetime set to failed-attempt time + the
    # 1s default delay; an ignored/zero delay would leave it at (or before)
    # the attempt finish time, well outside this window.
    assert pending.available_at >= first_run_start + timedelta(seconds=0.9)
    attempts = query_queue_attempts(queue.db_path, item_id=item.id).records
    assert len(attempts) == 1
    assert attempts[0].finished_at is not None
    delay_seconds = (pending.available_at - attempts[0].finished_at).total_seconds()
    assert 0.9 <= delay_seconds <= 2.5
    assert source.exists()
    first_master = master_csv.read_bytes()

    # Behavioral proof: an immediate invocation must not claim the item yet.
    # MoveFile still fails on purpose, so any early claim would show up in
    # processed/retry_scheduled instead of passing silently. Skipped only if
    # this machine already stalled past the due time (window assert above
    # still proves the delay); normally this runs within milliseconds.
    if datetime.now(timezone.utc) < pending.available_at - timedelta(seconds=0.8):
        early = _run_loop(queue, config, "early")
        assert early.processed == 0
        assert early.completed == 0
        assert early.retry_scheduled == 0
        still_pending = queue.get_item(item.id)
        assert still_pending is not None
        assert still_pending.status == QueueStatus.PENDING
        assert still_pending.available_at == pending.available_at

    pending = queue.get_item(item.id)
    assert pending is not None
    assert pending.available_at is not None
    remaining = (pending.available_at - datetime.now(timezone.utc)).total_seconds()
    time.sleep(min(max(remaining, 0.0) + 0.05, 2.0))
    monkeypatch.setattr(MoveFile, "execute", original_execute)
    second = _run_loop(queue, config, "second")
    completed = queue.get_item(item.id)
    assert second.processed == 1
    assert second.completed == 1
    assert second.failed == 0
    assert completed is not None
    assert completed.status == QueueStatus.SUCCESSFUL
    assert master_csv.read_bytes() == first_master
    with master_csv.open("r", encoding="utf-8", newline="") as handle:
        assert len(list(csv.DictReader(handle))) == 1
    assert (tmp_path / "done" / source.name).read_bytes() == source_bytes
    assert not source.exists()
