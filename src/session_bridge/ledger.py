"""SQLite-backed shared task ledger, cross-agent mailbox, and live inbox watcher.

Storage:
  - ~/.local/share/session-bridge/bridge.db  (SQLite WAL mode, 0600)
  - ~/.local/share/session-bridge/LEDGER.md  (auto-rendered Markdown board, 0600)

Python 3.9+ stdlib only.
"""

from __future__ import annotations

import datetime
import os
import signal
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import paths

VALID_TASK_STATUSES = (
    "in_progress",
    "needs_review",
    "changes_requested",
    "approved",
    "blocked",
    "done",
)
VALID_BALL_WITH = ("claude", "antigravity", "codex", "gemini", "user", "none")
VALID_MESSAGE_KINDS = (
    "handoff",
    "review_request",
    "review_verdict",
    "question",
    "note",
    "wake_request",
)

DELIVERY_LIVE = "live_wakeup"
DELIVERY_QUEUED = "queued_for_next_turn"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS tasks (
    slug TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'in_progress',
    ball_with TEXT NOT NULL DEFAULT 'none',
    owner_session TEXT NOT NULL DEFAULT '',
    worktree TEXT NOT NULL DEFAULT '',
    branch TEXT NOT NULL DEFAULT '',
    commit_sha TEXT NOT NULL DEFAULT '',
    pr_url TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    next_step TEXT NOT NULL DEFAULT '',
    updated_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_slug TEXT NOT NULL DEFAULT '',
    sender TEXT NOT NULL,
    recipient TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'note',
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    notified_at TEXT,
    acked_at TEXT,
    acked_by TEXT
);

CREATE INDEX IF NOT EXISTS idx_messages_recipient_ack ON messages(recipient, acked_at);
CREATE INDEX IF NOT EXISTS idx_messages_task ON messages(task_slug);

-- Heartbeat rows written by each running `wait-inbox`; cleared on exit/timeout.
-- Used by send_message to report whether delivery is live_wakeup or queued_for_next_turn.
CREATE TABLE IF NOT EXISTS watchers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target TEXT NOT NULL,
    session_prefix TEXT NOT NULL DEFAULT '',
    task_slug TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'inbox',
    pid INTEGER NOT NULL,
    started_at TEXT NOT NULL,
    expires_at REAL NOT NULL
);
"""


def _resolve_storage(data_dir: Optional[Path] = None) -> Tuple[Path, Path, Path]:
    base = Path(data_dir) if data_dir is not None else paths.bridge_data_dir()
    return base, base / "bridge.db", base / "LEDGER.md"


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def _pid_alive(pid: Optional[int]) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False


def _connect(data_dir: Optional[Path] = None) -> Tuple[sqlite3.Connection, Path, Path, Path]:
    base, db_path, ledger_md_path = _resolve_storage(data_dir)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    paths.chmod_dir_0700(base)
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=3000")
    conn.executescript(SCHEMA_SQL)
    try:
        conn.execute("ALTER TABLE watchers ADD COLUMN kind TEXT NOT NULL DEFAULT 'inbox'")
    except sqlite3.OperationalError:
        pass
    paths.enforce_db_permissions(base, db_path)
    return conn, base, db_path, ledger_md_path


def _commit_and_secure(conn: sqlite3.Connection, base: Path, db_path: Path) -> None:
    conn.commit()
    paths.enforce_db_permissions(base, db_path)


def _render_ledger_md(conn: sqlite3.Connection, db_path: Path, ledger_md_path: Path) -> None:
    tasks = [dict(r) for r in conn.execute("SELECT * FROM tasks ORDER BY updated_at DESC").fetchall()]
    unread = [
        dict(r)
        for r in conn.execute("SELECT * FROM messages WHERE acked_at IS NULL ORDER BY id DESC LIMIT 30").fetchall()
    ]

    lines: List[str] = [
        "# Cross-Agent Session Ledger",
        "",
        f"_Auto-generated at {_now_iso()} from `{db_path}`._",
        "",
        "## Active Tasks",
        "",
    ]
    active = [t for t in tasks if t["status"] != "done"]
    done = [t for t in tasks if t["status"] == "done"]

    if not active:
        lines.append("_No active tasks._")
    else:
        lines.append("| Slug | Status | Ball With | Branch / Commit | Worktree | Updated |")
        lines.append("| :--- | :--- | :--- | :--- | :--- | :--- |")
        for t in active:
            br = t["branch"] or "-"
            if t["commit_sha"]:
                br = f"`{br}` @ `{t['commit_sha'][:8]}`"
            else:
                br = f"`{br}`"
            wt = f"`{t['worktree']}`" if t["worktree"] else "-"
            lines.append(
                f"| **{t['slug']}** — {t['title']} | `{t['status']}` | **{t['ball_with']}** | {br} | {wt} | {t['updated_at']} |"
            )
        lines.append("")
        for t in active:
            lines.append(f"### `{t['slug']}`: {t['title']}")
            lines.append(
                f"- **Status:** `{t['status']}` | **Ball with:** `{t['ball_with']}` | **Updated by:** `{t['updated_by'] or '-'}`"
            )
            if t["worktree"]:
                lines.append(f"- **Worktree:** `{t['worktree']}`")
            if t["branch"] or t["commit_sha"]:
                lines.append(f"- **Branch / Commit:** `{t['branch']}` `{t['commit_sha']}`")
            if t["pr_url"]:
                lines.append(f"- **PR:** {t['pr_url']}")
            if t["summary"]:
                lines.append(f"- **Summary:** {t['summary']}")
            if t["next_step"]:
                lines.append(f"- **Next step:** {t['next_step']}")
            lines.append("")

    lines.append("## Unacknowledged Messages")
    lines.append("")
    if not unread:
        lines.append("_Inbox clear._")
    else:
        for m in unread:
            task_part = f" (`{m['task_slug']}`)" if m["task_slug"] else ""
            lines.append(
                f"- **#{m['id']} [{m['kind']}]** `{m['sender']}` -> **`{m['recipient']}`**{task_part} ({m['created_at']}): **{m['subject']}**"
            )
    lines.append("")

    if done:
        lines.append("## Recently Completed")
        lines.append("")
        for t in done[:15]:
            lines.append(f"- **`{t['slug']}`** ({t['title']}) — completed {t['updated_at']}")
        lines.append("")

    tmp = ledger_md_path.with_suffix(".md.tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    paths.chmod_file_0600(tmp)
    os.replace(tmp, ledger_md_path)


def upsert_task(
    slug: str,
    title: Optional[str] = None,
    status: Optional[str] = None,
    ball_with: Optional[str] = None,
    owner_session: Optional[str] = None,
    worktree: Optional[str] = None,
    branch: Optional[str] = None,
    commit_sha: Optional[str] = None,
    pr_url: Optional[str] = None,
    summary: Optional[str] = None,
    next_step: Optional[str] = None,
    updated_by: str = "",
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    clean_slug = slug.strip()
    if not clean_slug:
        raise ValueError("slug must be non-empty")
    if status is not None and status not in VALID_TASK_STATUSES:
        raise ValueError(f"status must be one of {VALID_TASK_STATUSES}, got {status!r}")
    if ball_with is not None and ball_with not in VALID_BALL_WITH:
        raise ValueError(f"ball_with must be one of {VALID_BALL_WITH}, got {ball_with!r}")

    now = _now_iso()
    conn, base, db_path, ledger_md_path = _connect(data_dir)
    try:
        existing_row = conn.execute("SELECT * FROM tasks WHERE slug = ?", (clean_slug,)).fetchone()
        existing = dict(existing_row) if existing_row else {}
        merged = {
            "slug": clean_slug,
            "title": title if title is not None else (existing.get("title") or clean_slug),
            "status": status if status is not None else (existing.get("status") or "in_progress"),
            "ball_with": ball_with if ball_with is not None else (existing.get("ball_with") or "none"),
            "owner_session": owner_session if owner_session is not None else existing.get("owner_session", ""),
            "worktree": worktree if worktree is not None else existing.get("worktree", ""),
            "branch": branch if branch is not None else existing.get("branch", ""),
            "commit_sha": commit_sha if commit_sha is not None else existing.get("commit_sha", ""),
            "pr_url": pr_url if pr_url is not None else existing.get("pr_url", ""),
            "summary": summary if summary is not None else existing.get("summary", ""),
            "next_step": next_step if next_step is not None else existing.get("next_step", ""),
            "updated_by": updated_by or existing.get("updated_by", ""),
            "created_at": existing.get("created_at") or now,
            "updated_at": now,
        }

        conflicts: List[str] = []
        if merged["worktree"] and merged["status"] != "done":
            rows = conn.execute(
                "SELECT slug, owner_session, status FROM tasks WHERE worktree = ? AND slug != ? AND status != 'done'",
                (merged["worktree"], clean_slug),
            ).fetchall()
            for r in rows:
                conflicts.append(
                    f"Worktree {merged['worktree']} is also claimed by active task '{r['slug']}' ({r['status']}, owner={r['owner_session'] or 'unset'})"
                )

        conn.execute(
            """
            INSERT INTO tasks (
                slug, title, status, ball_with, owner_session, worktree, branch,
                commit_sha, pr_url, summary, next_step, updated_by, created_at, updated_at
            ) VALUES (
                :slug, :title, :status, :ball_with, :owner_session, :worktree, :branch,
                :commit_sha, :pr_url, :summary, :next_step, :updated_by, :created_at, :updated_at
            )
            ON CONFLICT(slug) DO UPDATE SET
                title=excluded.title,
                status=excluded.status,
                ball_with=excluded.ball_with,
                owner_session=excluded.owner_session,
                worktree=excluded.worktree,
                branch=excluded.branch,
                commit_sha=excluded.commit_sha,
                pr_url=excluded.pr_url,
                summary=excluded.summary,
                next_step=excluded.next_step,
                updated_by=excluded.updated_by,
                updated_at=excluded.updated_at
            """,
            merged,
        )
        _commit_and_secure(conn, base, db_path)
        _render_ledger_md(conn, db_path, ledger_md_path)
        out: Dict[str, Any] = {"task": merged, "ledger_markdown": str(ledger_md_path)}
        if conflicts:
            out["warnings"] = conflicts
        return out
    finally:
        conn.close()


def list_tasks(
    status: str = "",
    ball_with: str = "",
    slug: str = "",
    include_done: bool = False,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    _, db_path, ledger_md_path = _resolve_storage(data_dir)
    if not db_path.is_file():
        return {"tasks": [], "unread_messages_total": 0, "ledger_markdown": str(ledger_md_path)}
    conn, _, _, _ = _connect(data_dir)
    try:
        clauses: List[str] = []
        params: List[Any] = []
        if slug:
            clauses.append("slug = ?")
            params.append(slug.strip())
        if status:
            clauses.append("status = ?")
            params.append(status.strip())
        elif not include_done and not slug:
            clauses.append("status != 'done'")
        if ball_with:
            clauses.append("ball_with = ?")
            params.append(ball_with.strip().lower())

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = [
            dict(r)
            for r in conn.execute(f"SELECT * FROM tasks {where} ORDER BY updated_at DESC", params).fetchall()
        ]
        unread_by_task = {
            r["task_slug"]: r["c"]
            for r in conn.execute(
                "SELECT task_slug, COUNT(*) AS c FROM messages WHERE acked_at IS NULL GROUP BY task_slug"
            ).fetchall()
        }
        for row in rows:
            row["unread_messages"] = unread_by_task.get(row["slug"], 0)
        total_unread = conn.execute("SELECT COUNT(*) FROM messages WHERE acked_at IS NULL").fetchone()[0]
        return {
            "tasks": rows,
            "unread_messages_total": total_unread,
            "ledger_markdown": str(ledger_md_path),
        }
    finally:
        conn.close()


def _recipient_matches(recipient: str, target: str, session_id: str = "") -> bool:
    """Return True if a watcher on ``(target, session_id)`` matches ``recipient``.

    Exact match works for any length (e.g. ``'claude'`` == ``'claude'``).
    Prefix matching requires both sides to be at least 6 characters so short
    tokens or single characters never falsely match UUIDs.
    """
    r = recipient.strip().lower()
    if not r:
        return False
    for raw_key in (target, session_id):
        key = raw_key.strip().lower()
        if not key:
            continue
        if r == key:
            return True
        if len(r) >= 6 and len(key) >= 6 and (key.startswith(r) or r.startswith(key)):
            return True
    return False


def _recipient_clause(target: str, session_id: str = "") -> Tuple[str, List[str]]:
    """Build a parameterized SQL WHERE fragment matching ``target`` or ``session_id``."""
    t = target.strip().lower()
    s = session_id.strip().lower()
    clauses: List[str] = []
    params: List[str] = []
    for key in (t, s):
        if not key:
            continue
        if key == s and s == t:
            continue
        clauses.append("recipient = ?")
        params.append(key)
        if len(key) >= 6:
            clauses.append(
                "(length(recipient) >= 6 AND ("
                "substr(?, 1, length(recipient)) = recipient "
                "OR substr(recipient, 1, length(?)) = ?"
                "))"
            )
            params.extend([key, key, key])
    if not clauses:
        return "1=1", []
    return "(" + " OR ".join(clauses) + ")", params


def _prune_and_fetch_watchers(conn: sqlite3.Connection, base: Path, db_path: Path) -> List[Dict[str, Any]]:
    now = time.time()
    rows = [dict(r) for r in conn.execute("SELECT * FROM watchers ORDER BY id ASC").fetchall()]
    stale = [r["id"] for r in rows if r["expires_at"] < now or not _pid_alive(r["pid"])]
    if stale:
        placeholders = ",".join("?" for _ in stale)
        conn.execute(f"DELETE FROM watchers WHERE id IN ({placeholders})", stale)
        _commit_and_secure(conn, base, db_path)
    return [r for r in rows if r["id"] not in stale]


def list_watchers(
    data_dir: Optional[Path] = None,
    kind: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Prune stale watchers and return currently active ``wait-inbox`` / ``dispatcher`` rows."""
    _, db_path, _ = _resolve_storage(data_dir)
    if not db_path.is_file():
        return []
    conn, base, db_path, _ = _connect(data_dir)
    try:
        rows = _prune_and_fetch_watchers(conn, base, db_path)
        if kind is not None:
            return [r for r in rows if (r.get("kind") or "inbox") == kind]
        return rows
    finally:
        conn.close()


def list_dispatchers(data_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Return currently active in-App ``agy-dispatcher`` watcher rows."""
    return list_watchers(data_dir=data_dir, kind="dispatcher")


def _live_watchers_for(
    conn: sqlite3.Connection,
    base: Path,
    db_path: Path,
    recipient: str,
    task_slug: str = "",
    kind: Optional[str] = "inbox",
) -> List[Dict[str, Any]]:
    live: List[Dict[str, Any]] = []
    for r in _prune_and_fetch_watchers(conn, base, db_path):
        if kind is not None and (r.get("kind") or "inbox") != kind:
            continue
        if r["task_slug"] and r["task_slug"] != task_slug:
            continue
        if _recipient_matches(recipient, r["target"], r["session_prefix"]):
            live.append(r)
    return live


def _register_watcher(
    target: str,
    session_id: str,
    task_slug: str,
    timeout_seconds: int,
    data_dir: Optional[Path] = None,
    kind: str = "inbox",
) -> int:
    conn, base, db_path, _ = _connect(data_dir)
    try:
        cur = conn.execute(
            "INSERT INTO watchers (target, session_prefix, task_slug, kind, pid, started_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                target.strip().lower(),
                session_id.strip().lower(),
                task_slug.strip(),
                kind.strip().lower() or "inbox",
                os.getpid(),
                _now_iso(),
                time.time() + max(1, timeout_seconds) + 5,
            ),
        )
        _commit_and_secure(conn, base, db_path)
        return int(cur.lastrowid or 0)
    finally:
        conn.close()


def _touch_watcher(
    watcher_id: int,
    timeout_seconds: int,
    data_dir: Optional[Path] = None,
) -> None:
    try:
        conn, base, db_path, _ = _connect(data_dir)
        try:
            conn.execute(
                "UPDATE watchers SET expires_at = ? WHERE id = ?",
                (time.time() + max(1, timeout_seconds) + 5, watcher_id),
            )
            _commit_and_secure(conn, base, db_path)
        finally:
            conn.close()
    except Exception:
        pass


def _unregister_watcher(watcher_id: int, data_dir: Optional[Path] = None) -> None:
    try:
        conn, base, db_path, _ = _connect(data_dir)
        try:
            conn.execute("DELETE FROM watchers WHERE id = ?", (watcher_id,))
            _commit_and_secure(conn, base, db_path)
        finally:
            conn.close()
    except Exception:
        pass


def send_message(
    recipient: str,
    subject: str,
    body: str,
    sender: str,
    kind: str = "note",
    task_slug: str = "",
    update_task_status: Optional[str] = None,
    update_ball_with: Optional[str] = None,
    data_dir: Optional[Path] = None,
    home: Optional[Path] = None,
) -> Dict[str, Any]:
    rec = recipient.strip().lower()
    if not rec:
        raise ValueError("recipient must be non-empty (agent role or session_id)")
    if kind not in VALID_MESSAGE_KINDS:
        raise ValueError(f"kind must be one of {VALID_MESSAGE_KINDS}, got {kind!r}")
    if update_task_status is not None and update_task_status not in VALID_TASK_STATUSES:
        raise ValueError(f"update_task_status must be one of {VALID_TASK_STATUSES}")
    if update_ball_with is not None and update_ball_with not in VALID_BALL_WITH:
        raise ValueError(f"update_ball_with must be one of {VALID_BALL_WITH}")

    now = _now_iso()
    clean_slug = task_slug.strip()
    conn, base, db_path, ledger_md_path = _connect(data_dir)
    try:
        cur = conn.execute(
            """
            INSERT INTO messages (task_slug, sender, recipient, kind, subject, body, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (clean_slug, sender.strip() or "unknown", rec, kind, subject.strip(), body, now),
        )
        msg_id = cur.lastrowid

        updated_task = None
        if clean_slug and (update_task_status is not None or update_ball_with is not None):
            t_row = conn.execute("SELECT * FROM tasks WHERE slug = ?", (clean_slug,)).fetchone()
            if t_row:
                new_status = update_task_status if update_task_status is not None else t_row["status"]
                new_ball = update_ball_with if update_ball_with is not None else t_row["ball_with"]
                conn.execute(
                    "UPDATE tasks SET status = ?, ball_with = ?, updated_by = ?, updated_at = ? WHERE slug = ?",
                    (new_status, new_ball, sender.strip(), now, clean_slug),
                )
                updated_task = {"slug": clean_slug, "status": new_status, "ball_with": new_ball}

        _commit_and_secure(conn, base, db_path)
        _render_ledger_md(conn, db_path, ledger_md_path)
        watcher_kind = "dispatcher" if rec == "antigravity-dispatcher" else "inbox"
        watchers = _live_watchers_for(conn, base, db_path, rec, clean_slug, kind=watcher_kind)
        watcher_pids = [int(w["pid"]) for w in watchers]
        dispatchers = _live_watchers_for(
            conn, base, db_path, "antigravity-dispatcher", "", kind="dispatcher"
        )
        dispatcher_pids = [int(w["pid"]) for w in dispatchers]

        res: Dict[str, Any] = {
            "message_id": msg_id,
            "recipient": rec,
            "kind": kind,
            "task_slug": clean_slug,
            "subject": subject.strip(),
            "created_at": now,
            "watcher_pids": watcher_pids,
        }
        if watchers:
            res["delivery"] = DELIVERY_LIVE
            res["delivery_note"] = (
                f"Active watcher(s) {watcher_pids} detected for this recipient; "
                "message will be picked up within ~1 s."
            )
        else:
            res["delivery"] = DELIVERY_QUEUED
            target_surface = ""
            resolved_id = rec
            if rec == "antigravity":
                target_surface = "antigravity"
            elif len(rec) >= 6:
                try:
                    from .adapters import antigravity

                    agy_meta = antigravity.resolve_antigravity_target(rec, home=home)
                except Exception:
                    agy_meta = None
                if agy_meta:
                    target_surface = str(agy_meta.get("surface") or "")
                    resolved_id = str(agy_meta.get("conversation_id") or rec)

            wake_options: List[str] = []
            if target_surface == "cli":
                wake_options.append(
                    f"session-bridge wake --target {resolved_id} --mode resume"
                )
            elif target_surface in ("app", "ide", "antigravity"):
                if dispatcher_pids:
                    wake_options.append(
                        f"session-bridge wake --target {resolved_id} --mode dispatch (live in-App dispatcher active)"
                    )
                wake_options.append(
                    f"session-bridge wake --target {resolved_id} --mode spawn (fresh headless agy --print turn)"
                )
                wake_options.append(
                    "Ask the user to type 'check inbox' in the open Antigravity App tab"
                )

            res["target_surface"] = target_surface
            res["dispatcher_pids"] = dispatcher_pids
            res["wake_options"] = wake_options

            if target_surface in ("app", "ide"):
                res["delivery_note"] = (
                    f"Target conversation lives in Antigravity {target_surface.upper()} (surface={target_surface}) "
                    "and has no active wait-inbox watcher. Sending does NOT wake an existing App tab, and "
                    "`agy --conversation <id>` only works for CLI threads ('trajectory not found' on App threads). "
                    "Use `bridge_wake_peer` / `session-bridge wake` (mode='dispatch' if a dispatcher is running, "
                    "or mode='spawn' for a fresh headless turn), or ask the user to prompt the open App tab."
                )
            elif target_surface == "cli":
                res["delivery_note"] = (
                    "Target is an Antigravity CLI conversation with no active wait-inbox watcher. "
                    "Use `bridge_wake_peer` (`mode='resume'`) or ask the user to prompt it."
                )
            else:
                res["delivery_note"] = (
                    "No active wait-inbox watcher is running for this recipient. The message is queued "
                    "in bridge.db and will only be seen when the recipient starts or resumes its next turn "
                    "(the session-bridge hook surfaces it then). Sending does NOT wake an idle session; "
                    "ask the user to nudge the recipient if an immediate reply is needed."
                )
        if updated_task:
            res["updated_task"] = updated_task
        return res
    finally:
        conn.close()


def check_inbox(
    target: str,
    session_id: str = "",
    task_slug: str = "",
    unread_only: bool = True,
    ack: bool = True,
    limit: int = 20,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    _, db_path, ledger_md_path = _resolve_storage(data_dir)
    if not db_path.is_file():
        return {"messages": [], "acknowledged_ids": []}
    conn, base, db_path, ledger_md_path = _connect(data_dir)
    try:
        rec_sql, params = _recipient_clause(target, session_id)
        clauses = [rec_sql]
        if unread_only:
            clauses.append("acked_at IS NULL")
        if task_slug.strip():
            clauses.append("task_slug = ?")
            params.append(task_slug.strip())

        where = " AND ".join(clauses)
        rows = [
            dict(r)
            for r in conn.execute(
                f"SELECT * FROM messages WHERE {where} ORDER BY id ASC LIMIT ?",
                [*params, limit],
            ).fetchall()
        ]
        acked_ids: List[int] = []
        if ack and rows:
            now = _now_iso()
            who = f"{target}:{session_id}".strip(":")
            acked_ids = [int(r["id"]) for r in rows if not r["acked_at"]]
            if acked_ids:
                placeholders = ",".join("?" for _ in acked_ids)
                conn.execute(
                    f"UPDATE messages SET acked_at = ?, notified_at = COALESCE(notified_at, ?), acked_by = ? "
                    f"WHERE id IN ({placeholders})",
                    [now, now, who, *acked_ids],
                )
                _commit_and_secure(conn, base, db_path)
                _render_ledger_md(conn, db_path, ledger_md_path)
                for r in rows:
                    if r["id"] in acked_ids:
                        r["acked_at"] = now
                        r["acked_by"] = who
        return {"messages": rows, "acknowledged_ids": acked_ids}
    finally:
        conn.close()


def ack_messages(
    ids: Sequence[int],
    acked_by: str = "",
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    clean_ids = [int(i) for i in ids]
    _, db_path, _ = _resolve_storage(data_dir)
    if not clean_ids or not db_path.is_file():
        return {"acknowledged_ids": []}
    now = _now_iso()
    conn, base, db_path, ledger_md_path = _connect(data_dir)
    try:
        placeholders = ",".join("?" for _ in clean_ids)
        conn.execute(
            f"UPDATE messages SET acked_at = ?, notified_at = COALESCE(notified_at, ?), acked_by = ? "
            f"WHERE id IN ({placeholders})",
            [now, now, acked_by, *clean_ids],
        )
        _commit_and_secure(conn, base, db_path)
        _render_ledger_md(conn, db_path, ledger_md_path)
        return {"acknowledged_ids": clean_ids, "acked_at": now}
    finally:
        conn.close()


def hook_peek_unnotified(
    role: str,
    session_id: str = "",
    data_dir: Optional[Path] = None,
) -> Optional[str]:
    """Fast (<5ms) check used by SessionStart/UserPromptSubmit/PreInvocation/BeforeAgent hooks.

    Marks surfaced messages ``notified_at`` so the hook notifies once without
    acknowledging them (leaving ``acked_at`` NULL until the agent reads full
    message bodies via ``bridge_check_inbox``).
    """
    _, db_path, _ = _resolve_storage(data_dir)
    if not db_path.is_file():
        return None
    conn, base, db_path, _ = _connect(data_dir)
    try:
        rec_sql, params = _recipient_clause(role, session_id)
        msgs = [
            dict(r)
            for r in conn.execute(
                f"SELECT id, task_slug, sender, kind, subject, created_at FROM messages "
                f"WHERE {rec_sql} AND acked_at IS NULL AND notified_at IS NULL ORDER BY id ASC LIMIT 10",
                params,
            ).fetchall()
        ]
        if not msgs:
            return None
        now = _now_iso()
        ids = [int(m["id"]) for m in msgs]
        placeholders = ",".join("?" for _ in ids)
        conn.execute(f"UPDATE messages SET notified_at = ? WHERE id IN ({placeholders})", [now, *ids])
        _commit_and_secure(conn, base, db_path)

        lines = [
            f"[session-bridge] {len(msgs)} new cross-agent message(s) waiting for {role}"
            + (f" ({session_id[:8]})" if session_id else "")
            + ". Call `bridge_check_inbox` to read full details:"
        ]
        for m in msgs:
            tpart = f" [task: {m['task_slug']}]" if m["task_slug"] else ""
            lines.append(f"  - #{m['id']} ({m['kind']}) from {m['sender']}{tpart}: {m['subject']}")
        return "\n".join(lines)
    finally:
        conn.close()


def wait_for_inbox(
    target: str,
    session_id: str = "",
    task_slug: str = "",
    timeout_seconds: int = 1800,
    poll_interval: float = 1.0,
    ack: bool = False,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Block until at least one unacknowledged message arrives, or timeout.

    While waiting, a row in ``watchers`` advertises this process PID so senders get
    ``delivery: "live_wakeup"``. The row is removed on return, timeout, Ctrl-C, or
    SIGTERM; if the process is killed hard, the stale row is pruned on the next
    watcher check or ``send_message`` call.
    """
    watcher_id = _register_watcher(target, session_id, task_slug, timeout_seconds, data_dir=data_dir)
    prev_term = None
    try:
        def _on_term(signum, frame):
            raise SystemExit(128 + signum)

        prev_term = signal.signal(signal.SIGTERM, _on_term)
    except (ValueError, OSError):
        prev_term = None

    try:
        deadline = time.monotonic() + max(1, timeout_seconds)
        while True:
            res = check_inbox(
                target=target,
                session_id=session_id,
                task_slug=task_slug,
                unread_only=True,
                ack=ack,
                limit=10,
                data_dir=data_dir,
            )
            if res["messages"]:
                return {"status": "received", **res}
            if time.monotonic() >= deadline:
                return {"status": "timeout", "messages": [], "acknowledged_ids": []}
            time.sleep(max(0.2, poll_interval))
    finally:
        _unregister_watcher(watcher_id, data_dir=data_dir)
        if prev_term is not None:
            try:
                signal.signal(signal.SIGTERM, prev_term)
            except (ValueError, OSError):
                pass
