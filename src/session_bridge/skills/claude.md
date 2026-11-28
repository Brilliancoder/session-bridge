---
name: session-handoff
description: >-
  Coordinate work, check the shared task ledger and cross-agent inbox, and read or hand off
  sessions across Claude Code, Antigravity, Codex CLI, and Gemini CLI via the session-bridge
  MCP server. Activate whenever a [session-bridge] hook banner appears or the user asks to
  check inbox/ledger or hand off/review work across agents.
---

# Cross-Agent Session Bridge, Ledger & Mailbox (Claude Code)

You share a live SQLite task ledger and mailbox (`~/.local/share/session-bridge/bridge.db` + `~/.local/share/session-bridge/LEDGER.md`) and read-only session adapters across **Claude Code**, **Antigravity**, **Codex CLI**, and **Gemini CLI** via the `session-bridge` MCP server.

## 1. Checking Inbox & Shared Ledger

Whenever a `[session-bridge]` hook notice appears in context, or the user asks to *"check inbox"* or *"what's on the ledger"*:
1. Call `bridge_check_inbox(target="claude", session_id="<your-session-id-if-known>")` to read and acknowledge waiting messages.
2. Call `ledger_list_tasks()` to inspect active tasks, `status`, `ball_with` (`claude` | `antigravity` | `codex` | `gemini` | `user` | `none`), `worktree`, `branch`, and `commit_sha`.
3. To inspect peer context, call `read_antigravity_session`, `read_codex_session`, or `read_gemini_session` with `mode="handoff"`.

## 2. Honest Delivery Semantics (Sending Does NOT Wake Idle Peers)

A message sent with `bridge_send_message` is received in one of two ways:
- **`live_wakeup`**: an active `session-bridge wait-inbox` watcher for that recipient is running right now (1 s poll) and will receive the message within ~1 s.
- **`queued_for_next_turn`**: no watcher is active; the message is stored in `bridge.db` and surfaced by the recipient's hook (`SessionStart` / `UserPromptSubmit` / `PreInvocation` / `BeforeAgent`) when the recipient next starts or takes a turn (or when the user asks it to check inbox).

Always read `delivery` (and `watcher_pids`) from the `bridge_send_message` response and report it accurately. Never tell the user a peer will pick up a message immediately unless `delivery == "live_wakeup"`.

If you want to resume automatically when a peer replies, launch a background watcher:

```bash
session-bridge wait-inbox --target claude --session <your-session-id> --timeout 1800
```

## 3. Sending a Handoff or Review Verdict

1. Record or update task state via `ledger_upsert_task(slug=..., title=..., status=..., ball_with=..., worktree=..., branch=..., commit_sha=..., summary=..., next_step=...)`.
2. Send a structured message via `bridge_send_message`:
   - `recipient`: `"antigravity"`, `"codex"`, `"gemini"`, or a specific session/conversation ID
   - `sender`: `"claude:<your-session-name-or-id>"`
   - `kind`: `"handoff"` | `"review_request"` | `"review_verdict"` | `"question"` | `"note"`
   - `task_slug`: `"<slug>"`
   - `update_task_status` / `update_ball_with`: atomically update the linked ledger row
3. Report the returned `delivery` status honestly to the user.

## 4. CLI Fallback

`session-bridge <inbox|send|wait-inbox|ledger-list|ledger-upsert|list-agy|read-agy|list-codex|read-codex|list-gemini|read-gemini> ...`
