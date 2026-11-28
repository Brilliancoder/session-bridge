"""Tests for the SQLite task ledger, mailbox, watcher wakeup tracking, and permissions."""

from __future__ import annotations

import os
import stat
import threading
import time
from pathlib import Path

from session_bridge import ledger


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_ledger_permissions_0700_0600(tmp_home) -> None:
    data_dir = tmp_home["data_dir"]
    res = ledger.upsert_task(
        slug="auth-fix",
        title="Fix auth flow",
        status="in_progress",
        ball_with="claude",
        worktree="/tmp/wt-auth",
        data_dir=data_dir,
    )
    assert res["task"]["slug"] == "auth-fix"
    assert _mode(data_dir) == 0o700
    assert _mode(data_dir / "bridge.db") == 0o600
    assert _mode(data_dir / "LEDGER.md") == 0o600
    for suffix in ("-wal", "-shm"):
        sidecar = data_dir / f"bridge.db{suffix}"
        if sidecar.exists():
            assert _mode(sidecar) == 0o600


def test_worktree_collision_warning(tmp_home) -> None:
    data_dir = tmp_home["data_dir"]
    ledger.upsert_task(slug="task-a", status="in_progress", worktree="/tmp/shared-wt", owner_session="s1", data_dir=data_dir)
    res = ledger.upsert_task(slug="task-b", status="in_progress", worktree="/tmp/shared-wt", owner_session="s2", data_dir=data_dir)
    assert "warnings" in res
    assert "task-a" in res["warnings"][0]


def test_queued_delivery_and_ack(tmp_home) -> None:
    data_dir = tmp_home["data_dir"]
    ledger.upsert_task(slug="t1", title="Task 1", status="in_progress", ball_with="antigravity", data_dir=data_dir)
    sent = ledger.send_message(
        recipient="claude",
        sender="antigravity:12345678",
        subject="Ready for review",
        body="Please review branch.",
        kind="review_request",
        task_slug="t1",
        update_task_status="needs_review",
        update_ball_with="claude",
        data_dir=data_dir,
    )
    assert sent["delivery"] == "queued_for_next_turn"
    assert sent["watcher_pids"] == []
    assert sent["updated_task"]["status"] == "needs_review"

    inbox_no_ack = ledger.check_inbox("claude", ack=False, data_dir=data_dir)
    assert len(inbox_no_ack["messages"]) == 1
    assert inbox_no_ack["acknowledged_ids"] == []

    inbox_ack = ledger.check_inbox("claude", ack=True, data_dir=data_dir)
    assert len(inbox_ack["acknowledged_ids"]) == 1
    assert ledger.check_inbox("claude", data_dir=data_dir)["messages"] == []


def test_live_wakeup_watcher_delivery(tmp_home) -> None:
    data_dir = tmp_home["data_dir"]
    received = {}

    def _watcher() -> None:
        received["result"] = ledger.wait_for_inbox(
            target="claude",
            session_id="abcdef123456",
            timeout_seconds=5,
            poll_interval=0.2,
            ack=True,
            data_dir=data_dir,
        )

    t = threading.Thread(target=_watcher, daemon=True)
    t.start()

    # Wait briefly for watcher registration
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and not ledger.list_watchers(data_dir=data_dir):
        time.sleep(0.05)

    sent = ledger.send_message(
        recipient="abcdef12",
        sender="codex:999999",
        subject="Ping",
        body="Live wakeup test",
        data_dir=data_dir,
    )
    assert sent["delivery"] == "live_wakeup"
    assert os.getpid() in sent["watcher_pids"]

    t.join(timeout=3.0)
    assert received["result"]["status"] == "received"
    assert received["result"]["messages"][0]["subject"] == "Ping"
    assert ledger.list_watchers(data_dir=data_dir) == []


def test_stale_watcher_pruning_and_short_prefix_safety(tmp_home) -> None:
    data_dir = tmp_home["data_dir"]
    conn, base, db_path, _ = ledger._connect(data_dir=data_dir)
    try:
        conn.execute(
            "INSERT INTO watchers (target, session_prefix, task_slug, pid, started_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("claude", "abcdef123456", "", 99999999, "2026-01-01", time.time() + 600),
        )
        ledger._commit_and_secure(conn, base, db_path)
    finally:
        conn.close()

    assert ledger.list_watchers(data_dir=data_dir) == []

    # Short 1-char recipient must not match a 12-char session prefix, nor LIKE wildcards
    assert ledger._recipient_matches("a", "claude", "abcdef123456") is False
    assert ledger._recipient_matches("%", "claude", "abcdef123456") is False
    assert ledger._recipient_matches("abcdef", "claude", "abcdef123456") is True
    assert ledger._recipient_matches("claude", "claude", "abcdef123456") is True
