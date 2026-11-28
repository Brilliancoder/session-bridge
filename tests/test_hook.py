"""Tests for the prompt-turn inbox notification hooks."""

from __future__ import annotations

import json

from session_bridge import hook, ledger


def test_hook_claude_notifies_once_without_acking(tmp_home) -> None:
    data_dir = tmp_home["data_dir"]
    ledger.send_message(
        recipient="claude",
        sender="antigravity:12345678",
        subject="Check PR",
        body="Full details",
        data_dir=data_dir,
    )

    code, out = hook.run_hook(
        "claude",
        stdin_text=json.dumps({"session_id": "abc12345", "hook_event_name": "UserPromptSubmit"}),
        data_dir=data_dir,
    )
    assert code == 0
    parsed = json.loads(out)
    assert parsed["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    assert "Check PR" in parsed["hookSpecificOutput"]["additionalContext"]

    # Second call should emit nothing (already notified_at), while acked_at remains NULL
    code2, out2 = hook.run_hook("claude", stdin_text="{}", data_dir=data_dir)
    assert code2 == 0
    assert out2 == ""
    assert len(ledger.check_inbox("claude", ack=False, data_dir=data_dir)["messages"]) == 1


def test_hook_antigravity_and_gemini_formats(tmp_home) -> None:
    data_dir = tmp_home["data_dir"]
    ledger.send_message(recipient="antigravity", sender="claude:111", subject="Agy msg", body="b", data_dir=data_dir)
    ledger.send_message(recipient="gemini", sender="claude:111", subject="Gem msg", body="b", data_dir=data_dir)

    code_a, out_a = hook.run_hook("antigravity", stdin_text=json.dumps({"conversationId": "conv1234"}), data_dir=data_dir)
    assert code_a == 0
    assert "Agy msg" in json.loads(out_a)["injectSteps"][0]["systemMessage"]["systemMessage"]

    code_g, out_g = hook.run_hook("gemini", stdin_text=json.dumps({"session_id": "gem12345"}), data_dir=data_dir)
    assert code_g == 0
    parsed_g = json.loads(out_g)
    assert parsed_g["hookSpecificOutput"]["hookEventName"] == "BeforeAgent"
    assert "Gem msg" in parsed_g["hookSpecificOutput"]["additionalContext"]


def test_hook_disable_env_and_malformed_stdin(tmp_home, monkeypatch) -> None:
    data_dir = tmp_home["data_dir"]
    ledger.send_message(recipient="gemini", sender="claude:1", subject="Hidden", body="b", data_dir=data_dir)

    monkeypatch.setenv("SESSION_BRIDGE_DISABLE_HOOK", "1")
    code, out = hook.run_hook("gemini", stdin_text="{}", data_dir=data_dir)
    assert code == 0
    assert out == "{}\n"

    monkeypatch.delenv("SESSION_BRIDGE_DISABLE_HOOK")
    code_bad, out_bad = hook.run_hook("antigravity", stdin_text="{not-valid-json", data_dir=data_dir)
    assert code_bad == 0
    assert out_bad == "{}\n"
