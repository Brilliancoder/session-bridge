"""Shared pytest fixtures for isolated home directories and synthetic CLI transcripts."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Dict

import pytest


@pytest.fixture()
def tmp_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Dict[str, Path]:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    data_dir = home / ".local" / "share" / "session-bridge"
    monkeypatch.setenv("SESSION_BRIDGE_DIR", str(data_dir))
    return {"home": home, "data_dir": data_dir, "tmp_path": tmp_path}


def seed_claude_session(home: Path, session_id: str = "11111111-2222-3333-4444-555555555555", pid: int = 999999) -> Path:
    claude_dir = home / ".claude"
    sessions_dir = claude_dir / "sessions"
    projects_dir = claude_dir / "projects" / "-tmp-demo-repo"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    projects_dir.mkdir(parents=True, exist_ok=True)

    (sessions_dir / f"{pid}.json").write_text(
        json.dumps({
            "sessionId": session_id,
            "pid": pid,
            "name": "Fix parser bug",
            "status": "idle",
            "cwd": "/tmp/demo-repo",
            "updatedAt": 1764000000000,
        }),
        encoding="utf-8",
    )

    transcript = projects_dir / f"{session_id}.jsonl"
    lines = [
        json.dumps({
            "type": "user",
            "cwd": "/tmp/demo-repo",
            "gitBranch": "fix/parser",
            "timestamp": "2026-11-20T10:00:00Z",
            "message": {"content": "<system-reminder>ignore</system-reminder>Please fix the CSV parser."},
        }),
        json.dumps({
            "type": "assistant",
            "timestamp": "2026-11-20T10:00:05Z",
            "message": {
                "id": "msg-1",
                "content": [
                    {"type": "text", "text": "Inspecting parser.py now."},
                    {"type": "tool_use", "id": "tu-1", "name": "Edit", "input": {"file_path": "/tmp/demo-repo/parser.py"}},
                ],
            },
        }),
        json.dumps({
            "type": "pr-link",
            "prNumber": 42,
            "prUrl": "https://github.com/org/repo/pull/42",
            "prRepository": "org/repo",
        }),
    ]
    transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")

    (claude_dir / "history.jsonl").write_text(
        json.dumps({
            "display": "Please fix the CSV parser.",
            "project": "/tmp/demo-repo",
            "sessionId": session_id,
            "timestamp": 1764000000000,
        }) + "\n",
        encoding="utf-8",
    )
    return transcript


def seed_antigravity_session(home: Path, conv_id: str = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee") -> Path:
    app_dir = home / ".gemini" / "antigravity"
    brain_dir = app_dir / "brain" / conv_id
    logs_dir = brain_dir / ".system_generated" / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)

    db_path = app_dir / "conversation_summaries.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE conversation_summaries (
            conversation_id TEXT PRIMARY KEY,
            title TEXT,
            preview TEXT,
            step_count INTEGER,
            last_modified_time TEXT,
            workspace_uris TEXT,
            status TEXT,
            parent_conversation_id TEXT,
            app_data_dir TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            conv_id,
            "Build auth middleware",
            "Auth middleware review",
            5,
            "2026-11-20T11:00:00Z",
            json.dumps(["file:///tmp/demo-repo"]),
            "active",
            "",
            str(app_dir),
        ),
    )
    conn.commit()
    conn.close()

    (brain_dir / "plan.md").write_text("# Plan\nAdd JWT verification.\n", encoding="utf-8")
    transcript = logs_dir / "transcript.jsonl"
    transcript.write_text(
        "\n".join([
            json.dumps({
                "type": "USER_INPUT",
                "created_at": "2026-11-20T11:00:00Z",
                "content": "<USER_REQUEST>Build auth middleware</USER_REQUEST>",
            }),
            json.dumps({
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-11-20T11:00:10Z",
                "content": "Implemented JWT checks in auth.py.",
                "tool_calls": [
                    {"name": "edit_file", "args": {"Path": "/tmp/demo-repo/auth.py"}},
                    {"name": "run_command", "args": {"CommandLine": "pytest -q"}},
                ],
            }),
        ]) + "\n",
        encoding="utf-8",
    )
    return transcript


def seed_codex_session(home: Path, session_id: str = "019ab1ab-e71f-7cd3-889a-3cd49a74b9b3") -> Path:
    codex_dir = home / ".codex"
    sess_dir = codex_dir / "sessions" / "2026" / "11" / "20"
    sess_dir.mkdir(parents=True, exist_ok=True)
    transcript = sess_dir / f"rollout-2026-11-20T12-00-00-{session_id}.jsonl"
    lines = [
        json.dumps({
            "timestamp": "2026-11-20T12:00:00Z",
            "type": "session_meta",
            "payload": {
                "id": session_id,
                "cwd": "/tmp/codex-repo",
                "cli_version": "0.63.0",
                "model_provider": "openai",
                "git": {"branch": "feat/codex"},
            },
        }),
        json.dumps({
            "timestamp": "2026-11-20T12:00:01Z",
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "<environment_context>\n<cwd>/tmp/codex-repo</cwd>\n</environment_context>"}],
            },
        }),
        json.dumps({
            "timestamp": "2026-11-20T12:00:02Z",
            "type": "turn_context",
            "payload": {"cwd": "/tmp/codex-repo", "model": "gpt-5.3-codex"},
        }),
        json.dumps({
            "timestamp": "2026-11-20T12:00:03Z",
            "type": "event_msg",
            "payload": {"type": "user_message", "message": "Optimize query planner"},
        }),
        json.dumps({
            "timestamp": "2026-11-20T12:00:04Z",
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "apply_patch",
                "arguments": json.dumps({"file_path": "/tmp/codex-repo/planner.py"}),
            },
        }),
        json.dumps({
            "timestamp": "2026-11-20T12:00:05Z",
            "type": "event_msg",
            "payload": {"type": "agent_message", "message": "Updated planner index selection."},
        }),
        json.dumps({
            "timestamp": "2026-11-20T12:00:05Z",
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "Updated planner index selection."}],
            },
        }),
    ]
    transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (codex_dir / "history.jsonl").write_text(
        json.dumps({"session_id": session_id, "ts": 1764000000, "text": "Optimize query planner"}) + "\n",
        encoding="utf-8",
    )
    return transcript


def seed_gemini_sessions(home: Path) -> Dict[str, Path]:
    gemini_dir = home / ".gemini"
    gemini_dir.mkdir(parents=True, exist_ok=True)
    (gemini_dir / "projects.json").write_text(
        json.dumps({"projects": {"/tmp/gem-json-proj": "hashjson"}}),
        encoding="utf-8",
    )

    # Legacy JSON format
    chats_json = gemini_dir / "tmp" / "hashjson" / "chats"
    chats_json.mkdir(parents=True, exist_ok=True)
    json_file = chats_json / "session-2026-11-19T10-00-aaaa1111.json"
    json_file.write_text(
        json.dumps({
            "sessionId": "aaaa1111-0000-0000-0000-000000000001",
            "projectHash": "hashjson",
            "startTime": "2026-11-19T10:00:00Z",
            "lastUpdated": "2026-11-19T10:01:00Z",
            "messages": [
                {"id": "m1", "timestamp": "2026-11-19T10:00:05Z", "type": "user", "content": "Audit SQL migrations"},
                {
                    "id": "m2",
                    "timestamp": "2026-11-19T10:00:15Z",
                    "type": "gemini",
                    "model": "gemini-3-pro-preview",
                    "content": "Checked migration 004.",
                    "toolCalls": [{"name": "write_file", "args": {"file_path": "/tmp/gem-json-proj/004.sql"}}],
                },
            ],
        }),
        encoding="utf-8",
    )

    # Newer JSONL format with .project_root and $set patches
    proj_jsonl = gemini_dir / "tmp" / "myproj"
    chats_jsonl = proj_jsonl / "chats"
    chats_jsonl.mkdir(parents=True, exist_ok=True)
    (proj_jsonl / ".project_root").write_text("/tmp/gem-jsonl-proj\n", encoding="utf-8")
    jsonl_file = chats_jsonl / "session-2026-11-20T15-00-bbbb2222.jsonl"
    jsonl_lines = [
        json.dumps({
            "sessionId": "bbbb2222-0000-0000-0000-000000000002",
            "projectHash": "hashjsonl",
            "startTime": "2026-11-20T15:00:00Z",
            "lastUpdated": "2026-11-20T15:00:00Z",
        }),
        json.dumps({
            "$set": {
                "messages": [
                    {
                        "id": "u1",
                        "timestamp": "2026-11-20T15:00:01Z",
                        "type": "user",
                        "content": [{"text": "<session_context>ignore</session_context>Refactor cache TTL"}],
                    }
                ],
                "lastUpdated": "2026-11-20T15:00:01Z",
            }
        }),
        json.dumps({
            "id": "g1",
            "timestamp": "2026-11-20T15:00:05Z",
            "type": "gemini",
            "model": "gemini-3-flash",
            "content": "Updated cache TTL to 300s.",
            "toolCalls": [{"name": "run_shell_command", "args": {"command": "pytest tests/test_cache.py"}}],
        }),
    ]
    jsonl_file.write_text("\n".join(jsonl_lines) + "\n", encoding="utf-8")
    return {"json": json_file, "jsonl": jsonl_file}
