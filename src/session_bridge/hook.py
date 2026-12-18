"""Fail-safe (<5ms) inbox notification hook for Claude Code, Antigravity, and Gemini CLI.

Usage:
  session-bridge hook claude
  session-bridge hook antigravity
  session-bridge hook gemini

Safety invariants:
  - Opt-out via ``SESSION_BRIDGE_DISABLE_HOOK=1`` (for headless/automated runs).
  - Marks surfaced previews ``notified_at`` so each message is shown once while
    leaving ``acked_at`` NULL until ``bridge_check_inbox`` reads the full body.
  - Swallows unexpected errors and exits 0 so it can never block an agent turn.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import List, Optional, Tuple

from . import ledger

JSON_STDOUT_MODES = ("antigravity", "gemini")


def _hook_disabled() -> bool:
    val = os.environ.get("SESSION_BRIDGE_DISABLE_HOOK", "").strip().lower()
    return val in ("1", "true", "yes", "on")


def run_hook(
    mode: str,
    stdin_text: Optional[str] = None,
    data_dir: Optional[Path] = None,
) -> Tuple[int, str]:
    """Execute hook logic and return ``(exit_code, stdout_text)``."""
    clean_mode = (mode or "claude").strip().lower()
    empty_json = "{}\n" if clean_mode in JSON_STDOUT_MODES else ""

    if _hook_disabled():
        return 0, empty_json

    try:
        raw = stdin_text if stdin_text is not None else sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}

        if clean_mode == "antigravity":
            conv_id = str(
                payload.get("conversationId")
                or os.environ.get("ANTIGRAVITY_CONVERSATION_ID")
                or ""
            )
            workspace = str(
                payload.get("workspace")
                or payload.get("workspacePath")
                or payload.get("cwd")
                or os.environ.get("ANTIGRAVITY_WORKSPACE")
                or ""
            )
            notice = ledger.hook_peek_unnotified(
                "antigravity", conv_id, workspace=workspace, data_dir=data_dir
            )
            if not notice:
                return 0, "{}\n"
            out = {
                "injectSteps": [
                    {
                        "systemMessage": {
                            "systemMessage": notice,
                        }
                    }
                ]
            }
            return 0, json.dumps(out) + "\n"

        if clean_mode == "gemini":
            session_id = str(payload.get("session_id") or payload.get("sessionId") or "")
            event_name = str(payload.get("hook_event_name") or payload.get("hookEventName") or "BeforeAgent")
            workspace = str(payload.get("cwd") or payload.get("workspace") or "")
            if not workspace and stdin_text is None:
                workspace = os.getcwd()
            notice = ledger.hook_peek_unnotified(
                "gemini", session_id, workspace=workspace, data_dir=data_dir
            )
            if not notice:
                return 0, "{}\n"
            out = {
                "hookSpecificOutput": {
                    "hookEventName": event_name,
                    "additionalContext": notice,
                }
            }
            return 0, json.dumps(out) + "\n"

        # Default: Claude Code (SessionStart / UserPromptSubmit)
        session_id = str(payload.get("session_id") or payload.get("sessionId") or "")
        event_name = str(payload.get("hook_event_name") or payload.get("hookEventName") or "UserPromptSubmit")
        workspace = str(payload.get("cwd") or payload.get("workspace") or "")
        if not workspace and stdin_text is None:
            workspace = str(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
        notice = ledger.hook_peek_unnotified(
            "claude", session_id, workspace=workspace, data_dir=data_dir
        )
        if not notice:
            return 0, ""
        out = {
            "hookSpecificOutput": {
                "hookEventName": event_name,
                "additionalContext": notice,
            }
        }
        return 0, json.dumps(out) + "\n"
    except Exception:
        return 0, empty_json


def main(argv: Optional[List[str]] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    mode = args[0] if args else "claude"
    code, output = run_hook(mode)
    if output:
        sys.stdout.write(output)
    return code


if __name__ == "__main__":
    sys.exit(main())
