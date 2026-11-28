"""Tests for Claude, Antigravity, Codex, and Gemini read-only session adapters."""

from __future__ import annotations

from conftest import (
    seed_antigravity_session,
    seed_claude_session,
    seed_codex_session,
    seed_gemini_sessions,
)

from session_bridge.adapters import antigravity, claude, codex, gemini


def test_claude_adapter(tmp_home) -> None:
    home = tmp_home["home"]
    seed_claude_session(home)

    listed_active = claude.list_claude_sessions(active_only=True, home=home)
    assert listed_active["total_matched"] == 0  # dead PID 999999

    listed_all = claude.list_claude_sessions(active_only=False, home=home)
    assert listed_all["total_matched"] == 1
    assert listed_all["sessions"][0]["name"] == "Fix parser bug"

    handoff = claude.read_claude_session("11111111", mode="handoff", home=home)
    assert "Fix parser bug" in handoff
    assert "parser.py" in handoff
    assert "ignore" not in handoff  # <system-reminder> stripped

    hits = claude.search_claude_sessions("CSV parser", scope="history", home=home)["hits"]
    assert len(hits) == 1


def test_antigravity_adapter(tmp_home) -> None:
    home = tmp_home["home"]
    seed_antigravity_session(home)

    listed = antigravity.list_antigravity_sessions(home=home)
    assert listed["total_matched"] == 1
    assert listed["sessions"][0]["title"] == "Build auth middleware"

    handoff = antigravity.read_antigravity_session("aaaaaaaa", mode="handoff", home=home)
    assert "JWT verification" in handoff
    assert "auth.py" in handoff

    hits = antigravity.search_antigravity_sessions("JWT checks", home=home)["hits"]
    assert len(hits) == 1


def test_codex_adapter(tmp_home) -> None:
    home = tmp_home["home"]
    seed_codex_session(home)

    listed = codex.list_codex_sessions(home=home)
    assert listed["total_matched"] == 1
    sess = listed["sessions"][0]
    assert sess["title"] == "Optimize query planner"
    assert sess["cwd"] == "/tmp/codex-repo"
    assert sess["model"] == "gpt-5.3-codex"
    assert sess["git_branch"] == "feat/codex"

    full = codex.read_codex_session("019ab1ab", mode="full", home=home)
    assert "environment_context" not in full
    assert "planner.py" in full
    # Deduplicated agent_message + response_item assistant message
    assert full.count("Updated planner index selection.") == 1

    hits_t = codex.search_codex_sessions("index selection", scope="transcripts", home=home)["hits"]
    assert len(hits_t) == 1
    hits_h = codex.search_codex_sessions("Optimize", scope="history", home=home)["hits"]
    assert len(hits_h) == 1


def test_gemini_adapter_json_and_jsonl(tmp_home) -> None:
    home = tmp_home["home"]
    seed_gemini_sessions(home)

    listed = gemini.list_gemini_sessions(home=home)
    assert listed["total_matched"] == 2
    cwds = {s["session_id"][:8]: s["cwd"] for s in listed["sessions"]}
    assert cwds["aaaa1111"] == "/tmp/gem-json-proj"
    assert cwds["bbbb2222"] == "/tmp/gem-jsonl-proj"

    read_json = gemini.read_gemini_session("aaaa1111", mode="handoff", home=home)
    assert "Audit SQL migrations" in read_json
    assert "004.sql" in read_json

    read_jsonl = gemini.read_gemini_session("bbbb2222", mode="handoff", home=home)
    assert "Refactor cache TTL" in read_jsonl
    assert "session_context" not in read_jsonl
    assert "Updated cache TTL to 300s." in read_jsonl

    hits = gemini.search_gemini_sessions("cache TTL", home=home)["hits"]
    assert len(hits) == 1
