"""Tests for surface-aware wakeup, ConversationService dispatcher, and EPERM resilience."""

from __future__ import annotations

import io
import json
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

import pytest
from conftest import seed_antigravity_session

from session_bridge import dispatcher, installer, ledger, paths, wake


def _seed_agy_cli_session(home: Path, conv_id: str = "cli11111-2222-3333-4444-555555555555") -> None:
    logs = home / ".gemini" / "antigravity-cli" / "brain" / conv_id / ".system_generated" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "transcript.jsonl").write_text(
        json.dumps({"type": "USER_INPUT", "content": "CLI session task"}) + "\n",
        encoding="utf-8",
    )


def test_send_message_reports_surface_and_wake_options(tmp_home) -> None:
    home = tmp_home["home"]
    data_dir = tmp_home["data_dir"]
    seed_antigravity_session(home, conv_id="app11111-2222-3333-4444-555555555555")
    _seed_agy_cli_session(home, conv_id="cli11111-2222-3333-4444-555555555555")

    res_app = ledger.send_message(
        recipient="app11111",
        sender="claude:111",
        subject="Review",
        body="Check this",
        data_dir=data_dir,
        home=home,
    )
    assert res_app["delivery"] == "queued_for_next_turn"
    assert res_app["target_surface"] == "app"
    assert any("--mode spawn" in opt for opt in res_app["wake_options"])
    assert not any("--conversation" in opt for opt in res_app["wake_options"])

    res_cli = ledger.send_message(
        recipient="cli11111",
        sender="claude:111",
        subject="Resume",
        body="Check CLI",
        data_dir=data_dir,
        home=home,
    )
    assert res_cli["delivery"] == "queued_for_next_turn"
    assert res_cli["target_surface"] == "cli"
    assert any("--mode resume" in opt for opt in res_cli["wake_options"])


def test_wake_peer_modes_and_loop_guard(tmp_home, monkeypatch) -> None:
    home = tmp_home["home"]
    data_dir = tmp_home["data_dir"]
    seed_antigravity_session(home, conv_id="app11111-2222-3333-4444-555555555555")
    _seed_agy_cli_session(home, conv_id="cli11111-2222-3333-4444-555555555555")

    fake_agy = tmp_home["tmp_path"] / "agy"
    fake_agy.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    fake_agy.chmod(0o755)

    # 1. Refuses --mode resume on an App conversation
    err_res = wake.wake_peer(
        target="app11111",
        mode="resume",
        agy_bin=str(fake_agy),
        home=home,
        data_dir=data_dir,
    )
    assert err_res["status"] == "error"
    assert "trajectory not found" in err_res["error"]

    # 2. Auto on App without dispatcher chooses spawn (never --conversation)
    dry_spawn = wake.wake_peer(
        target="app11111",
        mode="auto",
        blind=True,
        task_slug="blind-task",
        agy_bin=str(fake_agy),
        home=home,
        data_dir=data_dir,
        dry_run=True,
    )
    assert dry_spawn["status"] == "dry_run"
    assert dry_spawn["mode"] == "spawn"
    assert "--conversation" not in dry_spawn["command"]
    assert "--print" in dry_spawn["command"]
    assert "BLIND MODE ENABLED" in dry_spawn["prompt"]

    # 3. Auto on CLI chooses resume with full conversation ID
    dry_resume = wake.wake_peer(
        target="cli11111",
        mode="auto",
        agy_bin=str(fake_agy),
        home=home,
        data_dir=data_dir,
        dry_run=True,
    )
    assert dry_resume["mode"] == "resume"
    assert "--conversation" in dry_resume["command"]
    assert "cli11111-2222-3333-4444-555555555555" in dry_resume["command"]

    # 4. Loop guard blocks recursive wake when SESSION_BRIDGE_WAKE_DEPTH >= 1
    monkeypatch.setenv("SESSION_BRIDGE_WAKE_DEPTH", "1")
    blocked = wake.wake_peer(
        target="app11111",
        mode="spawn",
        agy_bin=str(fake_agy),
        home=home,
        data_dir=data_dir,
    )
    assert blocked["status"] == "blocked_by_wake_depth"


def test_dispatcher_conversation_service_and_secret_hygiene(tmp_home, monkeypatch) -> None:
    home = tmp_home["home"]
    data_dir = tmp_home["data_dir"]
    seed_antigravity_session(home, conv_id="app11111-2222-3333-4444-555555555555")

    with pytest.raises(ValueError, match="non-loopback"):
        dispatcher._validate_ls_address("example.com:49489")

    captured: List[Dict[str, Any]] = []
    secret_csrf = "test-csrf-do-not-persist"

    class _FakeResp:
        def __init__(self, payload: bytes) -> None:
            self._bio = io.BytesIO(payload)

        def read(self) -> bytes:
            return self._bio.read()

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    class _FakeOpener:
        def open(self, req: urllib.request.Request, timeout: float = 15.0) -> _FakeResp:
            captured.append({
                "url": req.full_url,
                "method": req.get_method(),
                "csrf": req.get_header("X-antigravity-csrf-token"),
                "proto": req.get_header("Connect-protocol-version"),
                "body": json.loads((req.data or b"{}").decode("utf-8")),
                "timeout": timeout,
            })
            return _FakeResp(json.dumps({"conversation": {"id": "new-app-conv-999"}}).encode("utf-8"))

    monkeypatch.setattr(urllib.request, "build_opener", lambda *args, **kwargs: _FakeOpener())
    monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", "localhost:49489")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", secret_csrf)
    monkeypatch.setenv("ANTIGRAVITY_PROJECT_ID", "proj-123")

    out_holder: Dict[str, Any] = {}

    def _run_disp() -> None:
        out_holder["res"] = dispatcher.run_dispatcher(
            timeout_seconds=5,
            poll_interval=0.1,
            min_interval_seconds=0.0,
            once=True,
            data_dir=data_dir,
            home=home,
        )

    disp_thread = threading.Thread(target=_run_disp, daemon=True)
    disp_thread.start()

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and not ledger.list_dispatchers(data_dir=data_dir):
        time.sleep(0.05)

    woke = wake.wake_peer(
        target="app11111",
        mode="auto",
        reply_to="claude:abc",
        blind=True,
        task_slug="blind-check",
        prompt="Run blind verification.",
        home=home,
        data_dir=data_dir,
    )
    assert woke["status"] == "dispatched"
    assert woke["mode"] == "dispatch"
    assert woke["delivery"] == "live_wakeup"

    disp_thread.join(timeout=4.0)

    assert out_holder["res"]["status"] == "dispatched"
    assert len(captured) == 1
    assert captured[0]["url"] == "http://localhost:49489/product.v1.ConversationService/CreateConversation"
    assert captured[0]["method"] == "POST"
    assert captured[0]["csrf"] == secret_csrf
    assert captured[0]["proto"] == "1"
    assert captured[0]["body"]["projectId"] == "proj-123"
    assert "BLIND MODE ENABLED" in captured[0]["body"]["prompt"][0]["text"]
    assert ledger.list_dispatchers(data_dir=data_dir) == []

    # Secret CSRF token must NEVER be persisted in SQLite or LEDGER.md
    ledger_txt = (data_dir / "LEDGER.md").read_text(encoding="utf-8")
    assert secret_csrf not in ledger_txt
    db_bytes = (data_dir / "bridge.db").read_bytes()
    assert secret_csrf.encode("utf-8") not in db_bytes


def test_eperm_resilience_in_paths_and_doctor(tmp_home, monkeypatch) -> None:
    home = tmp_home["home"]
    claude_dir = home / ".claude"
    claude_dir.mkdir(parents=True, exist_ok=True)
    mcp_cfg = home / ".claude.json"
    mcp_cfg.write_text("{}", encoding="utf-8")

    orig_exists = Path.exists
    orig_is_file = Path.is_file

    def _deny_claude_json_exists(self: Path) -> bool:
        if self == mcp_cfg:
            raise PermissionError(1, "Operation not permitted", str(self))
        return orig_exists(self)

    def _deny_claude_json_is_file(self: Path) -> bool:
        if self == mcp_cfg:
            raise PermissionError(1, "Operation not permitted", str(self))
        return orig_is_file(self)

    monkeypatch.setattr(Path, "exists", _deny_claude_json_exists)
    monkeypatch.setattr(Path, "is_file", _deny_claude_json_is_file)

    assert paths.resolve_confined_path(mcp_cfg, [home], must_be_file=True) is None
    doc = installer.doctor(home=home)
    assert doc["clients"]["claude"]["mcp"] == "permission_denied"
